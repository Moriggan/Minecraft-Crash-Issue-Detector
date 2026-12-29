"""Pair-specific proposals. A match needs positive evidence from both installed mods."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from compat_data import DataPatch, data_patches
from modrinth import Package
from version_rules import matches, numeric

SODIUM = "AANobbMI"
CONTINUITY = "1IjD5062"
INDIUM = "Orvt0mRa"
FABRIC_API = "P7dR8mSH"
FABRIC_RESOURCES = frozenset({"fabric-resource-loader-v0", "fabric-api"})


@dataclass(frozen=True)
class Compatibility:
    members: tuple[str, ...]
    generated: DataPatch | None = None
    # A version replacement must positively satisfy every known peer constraint.
    requires: tuple[tuple[str, ...], ...] = ()
    excludes: tuple[tuple[str, ...], ...] = ()
    projects: tuple[str, ...] = ()

    def accepts(self, version):
        return all(matches(version, spec) is True for spec in self.requires) and all(
            matches(version, spec) is False for spec in self.excludes
        )


@dataclass(frozen=True)
class Proposal:
    evidence: Compatibility
    reason: str
    mod_id: str
    old: str = ""
    package: Package | None = None


def _fits(version, installed):
    for edge in version.get("dependencies", []):
        project = edge.get("project_id")
        if not project:
            if edge.get("dependency_type") == "required":
                return False
            continue
        pin = edge.get("version_id")
        present = project in installed and (not pin or pin == installed[project])
        if (edge["dependency_type"] == "required" and not present) or (
            edge["dependency_type"] == "incompatible" and present
        ):
            return False
    return True


def _package(plan, version, old=""):
    try:
        package = Package.from_version(version)
    except (KeyError, ValueError, TypeError):
        return None
    if package.sha512 in plan.snapshot.values():
        return None
    peers = {v["project_id"]: v["id"] for v in plan.installed.values()}
    peers[package.project] = package.version_id
    if not _fits(version, peers):
        return None
    for name, peer in plan.installed.items():
        if name == old:
            continue
        for edge in peer.get("dependencies", []):
            if edge.get("project_id") != package.project:
                continue
            pin = edge.get("version_id")
            if edge["dependency_type"] == "required" and pin and pin != package.version_id:
                return None
            if edge["dependency_type"] == "incompatible" and (not pin or pin == package.version_id):
                return None
    return package


def _pinned_conflicts(installed, mods):
    """A Modrinth incompatibility may target one specific build of its peer."""
    builds = defaultdict(list)
    for name, release in installed.items():
        builds[release["project_id"], release["id"]].append(name)
    result = defaultdict(set)
    for name, release in installed.items():
        if name not in mods:
            continue
        for edge in release.get("dependencies", []):
            if edge.get("dependency_type") != "incompatible" or not edge.get("version_id"):
                continue
            targets = builds.get((edge.get("project_id"), edge["version_id"]), [])
            if len(targets) == 1 and name != targets[0]:
                result[targets[0]].add(name)
    return result


def _versions_for_pairs(plan, client, mods, owners):
    """Resolve version-bounded breaks without bypassing the loader's conflict rules."""
    pinned = _pinned_conflicts(plan.installed, mods)
    requests, excludes = defaultdict(list), defaultdict(list)
    for name, meta in mods.items():
        for (_, dep), spec in meta.needs.items():
            requests[dep].append(spec)
        for (_, dep), spec in meta.breaks.items():
            excludes[dep].append((name, spec))
    lookups = 0
    for key, old in sorted(owners.items()):
        if len(mods[old].versions) != 1 or old not in plan.installed:
            continue
        peers = excludes.get(key, [])
        current = mods[old].versions[key]
        conflicts = sorted(
            {name for name, spec in peers if name != old and matches(current, spec) is True}
            | pinned.get(old, set())
        )
        if not conflicts or any("*" in spec or "" in spec for _, spec in peers):
            continue
        if any(c.package and c.old in {old, *conflicts} for c in plan.changes):
            continue
        lookups += 1
        if lookups > 40 or len(plan.candidates) >= 60:
            plan.notes.append("Too many version conflicts. Review the remaining pairs manually.")
            break
        check = Compatibility(
            (old, *conflicts),
            requires=tuple(requests[key]),
            excludes=tuple(spec for _, spec in peers),
        )
        project = plan.installed[old]["project_id"]
        for version in client.releases(project, plan.game, plan.loader):
            if not check.accepts(version["version_number"]):
                continue
            package = _package(plan, version, old)
            if package:
                plan.candidates[package.version_id] = version
                rules = [" or ".join(spec) for name, spec in peers if name in conflicts]
                if old in pinned:
                    rules.append("this specific Modrinth build")
                reason = f"The other mod blocks {key} {current} ({', '.join(rules)}). Try {package.version} to keep both enabled."
                yield Proposal(check, reason, key, old, package)
                break
        else:
            plan.notes.append(
                f"No compatible stable release found for {old} with {', '.join(conflicts)}."
            )


def _indium(plan, client, mods, owners, known):
    """Indium's published dependency must pin the installed Sodium release exactly."""
    if (
        plan.loader != "fabric"
        or "indium" in known
        or not {"sodium", "continuity"} <= owners.keys()
    ):
        return
    a, b = owners["sodium"], owners["continuity"]
    sodium = plan.installed.get(a, {})
    continuity = plan.installed.get(b, {})
    number = numeric(mods[a].versions["sodium"])
    if not number or number[:2] != (0, 5) or a == b:
        return
    if sodium.get("project_id") != SODIUM or continuity.get("project_id") != CONTINUITY:
        return
    if any(
        plan.game not in v["game_versions"] or "fabric" not in v["loaders"]
        for v in (sodium, continuity)
    ):
        return
    if any(c.package and c.package.project == INDIUM for c in plan.changes):
        return
    if not any(v["project_id"] == FABRIC_API for v in plan.installed.values()):
        plan.notes.append(
            "Sodium + Continuity need a recognized Fabric API build. Install it and preview again for Indium."
        )
        return
    for version in client.releases(INDIUM, plan.game, plan.loader):
        if not any(
            edge.get("project_id") == SODIUM
            and edge.get("version_id") == sodium["id"]
            and edge.get("dependency_type") == "required"
            for edge in version.get("dependencies", [])
        ):
            continue
        package = _package(plan, version)
        if package:
            plan.candidates[package.version_id] = version
            evidence = Compatibility((a, b), projects=(SODIUM, CONTINUITY, FABRIC_API))
            reason = "Indium connects Continuity to the Fabric Rendering API on Sodium 0.5. This release specifies your exact Sodium build."
            yield Proposal(evidence, reason, "indium", package=package)
            return
    plan.notes.append(
        "Sodium + Continuity detected, but no Indium release pins this Sodium build. No bridge selected."
    )


def proposals(plan, client, mods, known):
    providers = defaultdict(list)
    for name, meta in mods.items():
        for key in meta.versions:
            providers[key].append(name)
    owners = {key: names[0] for key, names in providers.items() if len(names) == 1}
    if client:
        yield from _versions_for_pairs(plan, client, mods, owners)
    changing = {c.old for c in plan.changes if c.old}
    eligible = {
        name: meta
        for name, meta in mods.items()
        if name not in changing
        and all(key in owners for key in meta.versions)
        and all(
            matches(plan.game, spec) is not False
            for (_, dep), spec in meta.needs.items()
            if dep == "minecraft"
        )
    }
    active = {key: name for key, name in owners.items() if name in eligible}
    if client:
        yield from _indium(plan, client, eligible, active, known)
    if plan.loader == "fabric" and not (FABRIC_RESOURCES & known.keys()):
        return
    for members, reason, patch in data_patches(
        plan.folder, plan.game, plan.loader, mods, plan.notes
    ):
        if patch.mod_id in known or any(name not in eligible for name in members):
            continue
        if any(
            dep in known and matches(known[dep], spec) is True
            for name in members
            for (_, dep), spec in mods[name].breaks.items()
        ):
            continue
        yield Proposal(Compatibility(members, patch), reason, patch.mod_id)
