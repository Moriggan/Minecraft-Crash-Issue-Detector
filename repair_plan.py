"""Compute a read-only repair preview from a fresh inventory and optional catalog data."""

from __future__ import annotations

import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from compatibility import FABRIC_RESOURCES, Compatibility, proposals
from mod_scan import BUILTINS, Descriptor, inspect_jar, mod_directory, scan_mods
from modrinth import Modrinth, Package, digest, jar_name
from version_rules import matches, numeric

# Known mod IDs whose public project IDs do not have to be guessed from a title.
# A matching descriptor is still required in the downloaded file.
LIBRARIES = {
    "fabric-api": "P7dR8mSH",
    "fabric-language-kotlin": "Ha28R6CL",
    "cloth-config": "9s6osm5g",
    "architectury": "lhGA9TYQ",
    "geckolib": "8BmcQJ2H",
    "moonlight": "twkfQtEc",
    "creativecore": "OsZiaDHq",
    "balm": "MBAkmtvl",
    "puzzleslib": "QAGBst4M",
    "kotlinforforge": "ordsPcFz",
    "resourcefullib": "G1hIVOrD",
    "curios": "vvuO3ImH",
    "citadel": "jJfV67b1",
    "bookshelf": "VUkUwfUG",
    "patchouli": "nU0bVIaL",
    "collective": "e0M1UDsY",
    "trinkets": "5aaWibi9",
    "sodium": "AANobbMI",
    "modmenu": "mOgUt4GM",
    "yet_another_config_lib_v3": "1eAoo2KR",
}
LOADERS = ("fabric", "forge", "neoforge")
FABRIC_MODULES = {
    "fabric",
    "fabric-api-base",
    "fabric-resource-loader-v0",
    "fabric-screen-api-v1",
    "fabric-key-binding-api-v1",
    "fabric-lifecycle-events-v1",
    "fabric-rendering-v1",
    "fabric-networking-api-v1",
    "fabric-command-api-v2",
    "fabric-item-api-v1",
    "fabric-renderer-api-v1",
    "fabric-registry-sync-v0",
    "fabric-resource-conditions-api-v1",
    "fabric-api-lookup-api-v1",
    "fabric-events-interaction-v0",
    "fabric-transfer-api-v1",
}


@dataclass(frozen=True)
class Change:
    old: str
    package: Package | None
    reason: str
    expected_ids: frozenset[str] = frozenset()
    compatibility: Compatibility | None = None

    @property
    def payload(self):
        if self.compatibility and self.compatibility.generated:
            return self.compatibility.generated
        return self.package

    @property
    def target(self):
        return self.payload.name if self.payload else self.old + ".disabled"

    @property
    def kind(self):
        if self.compatibility:
            if self.compatibility.generated:
                return "Generate"
            return "Match" if self.old else "Bridge"
        return "Disable" if not self.package else ("Update" if self.old else "Install")

    @property
    def label(self):
        return f"{self.old}  →  {self.target}" if self.old else self.target


@dataclass
class Plan:
    folder: Path
    game: str
    loader: str
    snapshot: dict[str, str]
    size: int
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Only catalog identities and dependency metadata, never a local path from a remote response.
    installed: dict[str, dict] = field(default_factory=dict)
    candidates: dict[str, dict] = field(default_factory=dict)


def regular(path: Path, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or not (
        stat.S_ISDIR if directory else stat.S_ISREG
    )(info.st_mode):
        raise ValueError(f"Expected a regular {'folder' if directory else 'file'} at {path}.")
    return info


def snapshot(folder: Path):
    regular(folder, directory=True)
    hashes = {}
    size = 0
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() == ".jar":
            size += regular(path).st_size
            hashes[jar_name(path.name)] = digest(path)
    if len(hashes) != len({k.casefold() for k in hashes}):
        raise ValueError("Two JAR names differ only in letter case. Review them manually.")
    return hashes, size


def _active(descriptors, loader):
    for entry in descriptors:
        if entry.loader == loader:
            return entry
    # Some NeoForge projects still publish their descriptor as mods.toml.
    if loader == "neoforge":
        return next((d for d in descriptors if d.loader == "forge"), None)
    return None


def _versions(mods: dict[str, Descriptor], game: str):
    result = {"minecraft": game} if game else {}
    for meta in mods.values():
        result.update(meta.versions)
        for key, version in meta.bundled.items():
            result.setdefault(key, version)
        for alias in meta.aliases:
            result.setdefault(alias, "")
    return result


def violations(mods: dict[str, Descriptor], game: str):
    versions = _versions(mods, game)
    result = {}
    for meta in mods.values():
        for (owner, dep), ranges in meta.needs.items():
            if dep in versions and matches(versions[dep], ranges) is False:
                result[owner, dep] = (
                    f"{owner} requires {dep} {' or '.join(ranges)} (found {versions[dep]})"
                )
        for (owner, dep), ranges in meta.breaks.items():
            if dep in versions and matches(versions[dep], ranges) is True:
                result[owner, dep] = f"{owner} declares a conflict with {dep} {' or '.join(ranges)}"
    return result


def _edges(version, kind):
    for edge in version.get("dependencies", []):
        if edge.get("dependency_type") == kind and edge.get("project_id"):
            yield edge["project_id"], edge.get("version_id")


def _local_actions(plan, scan, mods):
    versions = _versions(mods, plan.game)
    required = {dep for m in mods.values() for _, dep in m.needs}
    disabled = set()

    def disable(name, why):
        if name not in disabled:
            plan.changes.append(Change(name, None, why))
            disabled.add(name)

    for key, names in sorted(scan.duplicates.items()):
        if not all(name in mods and set(mods[name].versions) == {key} for name in names):
            plan.notes.append(
                f"{key} has multiple providers. Review their loaders and other IDs manually."
            )
            continue
        constraints = [
            ranges
            for meta in mods.values()
            for (_, dep), ranges in meta.needs.items()
            if dep == key
        ]
        eligible = [
            name
            for name in names
            if all(matches(mods[name].versions[key], ranges) is True for ranges in constraints)
            and all(
                matches(plan.game, ranges) is True
                for (_, dep), ranges in mods[name].needs.items()
                if dep == "minecraft"
            )
        ]
        if not eligible:
            plan.notes.append(
                f"No duplicate build of {key} could be verified against all version requirements."
            )
            continue
        numbers = [numeric(mods[name].versions[key]) for name in eligible]
        if len({plan.snapshot[name] for name in eligible}) == 1:
            keep = eligible[0]
        elif None not in numbers and numbers.count(max(numbers)) == 1:
            keep = eligible[numbers.index(max(numbers))]
        else:
            plan.notes.append(f"Cannot choose between duplicate builds of {key}.")
            continue
        for name in names:
            if name != keep:
                disable(name, f"Duplicate {key}. Keep {keep}.")

    versions = _versions({n: m for n, m in mods.items() if n not in disabled}, plan.game)
    for filename, meta in mods.items():
        if filename in disabled:
            continue
        for (owner, dep), ranges in meta.breaks.items():
            if dep in BUILTINS or dep not in versions or matches(versions[dep], ranges) is not True:
                continue
            targets = scan.owners.get(dep, set()) - disabled
            if len(targets) != 1 or filename in targets:
                continue
            target = next(iter(targets))
            if target not in mods:
                continue
            for candidate in [target, filename]:
                if (
                    not (
                        set(mods[candidate].versions)
                        | mods[candidate].aliases
                        | mods[candidate].bundled.keys()
                    )
                    & required
                ):
                    disable(
                        candidate,
                        f"{owner} declares a hard conflict with {dep} {' or '.join(ranges)}.",
                    )
                    break
            else:
                plan.notes.append(
                    f"Other mods require both {owner} and {dep}. Resolve this conflict manually."
                )
    return disabled


def make_plan(
    path: Path,
    game: str,
    loader: str,
    client: Modrinth | None = None,
    *,
    compatibility: bool = True,
) -> Plan:
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){1,3}", game) or loader not in LOADERS:
        raise ValueError("Confirm the Minecraft release number and loader first.")
    folder = mod_directory(path).absolute()
    hashes, size = snapshot(folder)
    scan = scan_mods(folder)
    plan = Plan(folder, game, loader, hashes, size)
    mods = {
        name: active
        for name, entries in scan.descriptors.items()
        if (active := _active(entries, loader)) is not None
    }
    plan.notes.extend(scan.warnings)
    disabled = _local_actions(plan, scan, mods)
    if client is not None:
        _online_actions(plan, scan, mods, disabled, client)
    else:
        plan.notes.append(
            "Offline mode. Enable Modrinth to look for downloads and version replacements."
        )
    if compatibility:
        for proposal in proposals(plan, client, mods, _versions(mods, game)):
            # Keep a manual disable fallback, but never allow both choices together.
            change = Change(
                proposal.old,
                proposal.package,
                proposal.reason,
                frozenset({proposal.mod_id}),
                proposal.evidence,
            )
            plan.changes.append(change)
        plan.changes.sort(key=lambda c: 0 if c.compatibility else 1)
    plan.notes = list(dict.fromkeys(plan.notes))
    return plan


def _online_actions(plan, scan, mods, disabled, client):
    found = client.identify(sorted(set(plan.snapshot.values())))
    plan.installed = {n: found[h] for n, h in plan.snapshot.items() if h in found}
    projects = defaultdict(list)
    for name, version in plan.installed.items():
        if name not in disabled:
            projects[version["project_id"]].append(name)

    needed = set()
    forces = {}
    reasons = {}
    pins = defaultdict(set)
    expected = defaultdict(set)
    active = {n: m for n, m in mods.items() if n not in disabled}
    known = _versions(active, plan.game)
    ranges_by_project = defaultdict(list)
    required_ids = {dep for meta in active.values() for _, dep in meta.needs}
    required_projects = {pid for v in plan.installed.values() for pid, _ in _edges(v, "required")}

    for filename, version in plan.installed.items():
        if filename in disabled:
            continue
        project = version["project_id"]
        if plan.loader not in version["loaders"] or plan.game not in version["game_versions"]:
            forces[project] = f"{filename} is not listed for {plan.loader} {plan.game}."
            continue
        for pid, pin in _edges(version, "incompatible"):
            for target in projects[pid]:
                if (
                    target in disabled
                    or target == filename
                    or (pin and plan.installed[target]["id"] != pin)
                ):
                    continue
                if (
                    pid in required_projects
                    or target not in mods
                    or required_ids & (set(mods[target].versions) | mods[target].aliases)
                ):
                    plan.notes.append(
                        f"Review conflict between {target} and {filename}. A dependency may need both."
                    )
                else:
                    plan.changes.append(
                        Change(target, None, f"Modrinth lists a conflict with {filename}.")
                    )
                    disabled.add(target)

    for filename, meta in active.items():
        if filename in disabled:
            continue
        for (owner, dep), ranges in meta.needs.items():
            if dep in known:
                # A replacement must also keep peers whose requirements are met today.
                targets = (
                    {filename} if dep == "minecraft" else scan.owners.get(dep, set()) - disabled
                )
                target = next(iter(targets)) if len(targets) == 1 else None
                if dep != "minecraft" and target in plan.installed:
                    ranges_by_project[plan.installed[target]["project_id"]].append(ranges)
                satisfied = matches(known[dep], ranges)
                if satisfied is None:
                    plan.notes.append(
                        f"Check {owner} → {dep} {' or '.join(ranges)} manually. Version not comparable."
                    )
                elif not satisfied:
                    reason = f"{owner} requires {dep} {' or '.join(ranges)} (found {known[dep]})."
                    if target in plan.installed:
                        pid = plan.installed[target]["project_id"]
                        forces[pid] = reason
                    else:
                        plan.notes.append(reason + " No unique project match.")
            elif dep in FABRIC_MODULES and plan.loader == "fabric" and "fabric-api" not in known:
                pid = LIBRARIES["fabric-api"]
                expected[pid].update({"fabric-api", dep})
                needed.add(pid)
                reasons[pid] = f"{owner} needs modules supplied by Fabric API."
            elif dep not in BUILTINS and dep in LIBRARIES:
                pid = LIBRARIES[dep]
                expected[pid].add(dep)
                ranges_by_project[pid].append(ranges)
                needed.add(pid)
                reasons[pid] = f"{owner} requires {dep} {' or '.join(ranges)}."
            elif dep not in BUILTINS and not plan.installed.get(filename):
                plan.notes.append(f"Check {dep} for {owner} manually. No verified project mapping.")
    if len(plan.installed) < len(plan.snapshot):
        plan.notes.append(
            f"Modrinth matched {len(plan.installed)} of {len(plan.snapshot)} installed JARs by SHA-512. Unmatched files are never replaced by name."
        )

    def require(version, label):
        for pid, pin in _edges(version, "required"):
            needed.add(pid)
            reasons.setdefault(pid, f"Required by {label} on Modrinth.")
            if pin:
                pins[pid].add(pin)

    for name, version in plan.installed.items():
        if name not in disabled and version["project_id"] not in forces:
            require(version, name)

    # Follow required dependencies of replacements too. Limit network fan-out and cycles.
    pending = set(forces) | needed
    visited = set()
    while pending:
        project = min(pending)
        pending.remove(project)
        if project in visited:
            continue
        visited.add(project)
        names = projects[project]
        if len(names) > 1 or any(n in disabled for n in names):
            plan.notes.append(
                f"Project {project} has conflicting installed copies. Check manually."
            )
            continue
        old = names[0] if names else ""
        if (
            old
            and project not in forces
            and (not pins[project] or pins[project] == {plan.installed[old]["id"]})
        ):
            continue
        if len(pins[project]) > 1:
            plan.notes.append(f"Inconsistent required versions for project {project}.")
            continue
        if len(plan.candidates) >= 60:
            raise ValueError(
                "Too many linked downloads for one repair. Review this modpack manually."
            )
        releases = client.releases(project, plan.game, plan.loader)
        release = next(
            (
                v
                for v in releases
                if (not pins[project] or v["id"] in pins[project])
                and all(
                    matches(v["version_number"], spec) is not False
                    for spec in ranges_by_project[project]
                )
            ),
            None,
        )
        if not release:
            plan.notes.append(
                f"No matching stable release for {old or project}. {reasons.get(project, '')}"
            )
            continue
        try:
            package = Package.from_version(release)
        except (KeyError, ValueError, TypeError):
            plan.notes.append(f"No verified primary download for {project}.")
            continue
        if package.sha512 in plan.snapshot.values():
            plan.notes.append(f"Latest matching release of {old or project} is already installed.")
            continue
        # Never replace an unrecognized JAR, even when its name resembles a project.
        reason = forces.get(project) or reasons[project]
        if pins[project]:
            reason += f" Pinned version {release['id']}."
        plan.changes.append(Change(old, package, reason, frozenset(expected[project])))
        plan.candidates[package.version_id] = release
        require(release, package.name)
        pending.update(needed - visited)


def check_selection(plan: Plan, changes: list[Change]):
    """Protect the dependency graph when the user chooses a subset of the preview."""
    if not changes or any(change not in plan.changes for change in changes):
        raise ValueError("Select at least one change from the current preview.")
    replaced = [change.old for change in changes if change.old]
    if len(replaced) != len(set(replaced)):
        raise ValueError("Conflicting changes target the same installed mod. Select only one.")
    targets = set()
    retained = {name.casefold() for name in plan.snapshot if name not in replaced}
    for change in changes:
        if change.compatibility and any(
            name in replaced and name != change.old for name in change.compatibility.members
        ):
            raise ValueError(
                "Keep both source mods unchanged for this patch. Apply other updates first and preview again."
            )
        if change.old and jar_name(change.old) not in plan.snapshot:
            raise ValueError("Unknown original file. Preview again.")
        target = jar_name(change.target, disabled=not change.payload)
        if target.casefold() in targets | retained or (
            target != change.old and os.path.lexists(plan.folder / target)
        ):
            raise ValueError(
                f"{target} already exists or would be overwritten. Review the selection."
            )
        targets.add(target.casefold())

    original = {version["project_id"]: version["id"] for version in plan.installed.values()}
    final = {name: version for name, version in plan.installed.items() if name not in replaced}
    downloads = {c.target for c in changes if c.package}
    for change in changes:
        if change.package:
            change.package.validate()
            final[change.target] = plan.candidates[change.package.version_id]
    projects = {v["project_id"]: v["id"] for v in final.values()}
    for change in changes:
        if change.compatibility and not set(change.compatibility.projects) <= projects.keys():
            raise ValueError("Keep the required projects installed for this compatibility patch.")
    for name, version in final.items():
        for pid, pin in _edges(version, "required"):
            if (pid not in projects or (pin and pin != projects[pid])) and (
                name in downloads or original.get(pid) != projects.get(pid)
            ):
                raise ValueError(
                    f"{name} requires project {pid}. Include its matching release or skip that change."
                )
        for pid, pin in _edges(version, "incompatible"):
            if (
                pid in projects
                and (not pin or pin == projects[pid])
                and (name in downloads or projects[pid] != original.get(pid))
            ):
                raise ValueError(f"The selection introduces a conflict between {name} and {pid}.")


def validate_staged(plan: Plan, changes: list[Change], stage: Path):
    """Inspect real bytes before removing any active file."""
    inventory = scan_mods(plan.folder)
    original = {
        name: chosen
        for name, descriptors in inventory.descriptors.items()
        if (chosen := _active(descriptors, plan.loader)) is not None
    }
    replaced = {change.old for change in changes}
    final = {n: m for n, m in original.items() if n not in replaced}
    ids = {
        mod_id
        for name, descriptors in inventory.descriptors.items()
        if name not in replaced
        for meta in descriptors
        for mod_id in meta.versions.keys() | meta.aliases | meta.bundled.keys()
    }
    updated_ids = set()
    for change in changes:
        if not change.payload:
            continue
        path = stage / change.target
        if regular(path).st_size != change.payload.size or digest(path) != change.payload.sha512:
            raise ValueError(f"File verification failed for {path.name}.")
        descriptors, warnings = inspect_jar(path)
        chosen = _active(descriptors, plan.loader)
        if not chosen or warnings:
            raise ValueError(f"{path.name} does not contain valid {plan.loader} metadata.")
        previous_ids = {
            key for meta in inventory.descriptors.get(change.old, []) for key in meta.versions
        }
        provided = set(chosen.versions) | chosen.aliases | chosen.bundled.keys()
        if change.compatibility:
            for key in change.expected_ids:
                if key not in chosen.versions or not change.compatibility.accepts(
                    chosen.versions[key]
                ):
                    raise ValueError(
                        f"The actual version in {path.name} does not match the compatibility rule."
                    )
        if (
            not change.expected_ids <= provided
            or (previous_ids and not previous_ids & provided)
            or ids & set(chosen.versions)
        ):
            raise ValueError(
                f"Unexpected or duplicate mod ID in {path.name}. Check the file manually."
            )
        ids.update(provided)
        updated_ids.update(provided)
        final[change.target] = chosen

    before, after = _versions(original, plan.game), _versions(final, plan.game)
    for change in changes:
        if not change.payload:
            continue
        if (
            change.compatibility
            and change.compatibility.generated
            and plan.loader == "fabric"
            and not FABRIC_RESOURCES.intersection(after)
        ):
            raise ValueError("Keep Fabric API or its resource loader for generated patches.")
        # Catalog dependency links can omit requirements declared by the actual JAR.
        for (_, dep), spec in final[change.target].needs.items():
            if dep in BUILTINS:
                continue
            if dep not in after or (
                change.compatibility and matches(after[dep], spec) is not True
            ):
                raise ValueError(
                    f"Cannot verify {dep} for {change.target}. Check the required libraries."
                )
    existing = violations(original, plan.game)
    for pair, problem in violations(final, plan.game).items():
        if pair not in existing or updated_ids.intersection(pair):
            raise ValueError(f"Repair would leave incompatible versions. {problem}")
    for meta in final.values():
        for owner, dep in meta.needs:
            if dep in before and dep not in after:
                raise ValueError(f"Cannot disable {dep}. It is required by {owner}.")
