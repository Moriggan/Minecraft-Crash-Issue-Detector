"""Inspect mod IDs and dependencies without executing or extracting JARs."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.8–3.10
    import tomli as tomllib


BUILTINS = {"minecraft", "java", "forge", "neoforge", "fabricloader", "quilt_loader"}
DESCRIPTORS = ("fabric.mod.json", "META-INF/mods.toml", "META-INF/neoforge.mods.toml")
MAX_DESCRIPTOR = 1024 * 1024
ARCHIVE_ERRORS = (OSError, zipfile.BadZipFile, EOFError, RuntimeError, ValueError, zlib.error)


@dataclass
class Descriptor:
    loader: str
    versions: dict[str, str]
    aliases: set[str] = field(default_factory=set)
    needs: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    breaks: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    bundled: dict[str, str] = field(default_factory=dict)


@dataclass
class Inventory:
    descriptors: dict[str, list[Descriptor]] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)
    owners: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    aliases: set[str] = field(default_factory=set)
    required: set[tuple[str, str]] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)

    @property
    def duplicates(self) -> dict[str, list[str]]:
        return {key: sorted(paths) for key, paths in self.owners.items() if len(paths) > 1}

    @property
    def missing(self) -> list[tuple[str, str]]:
        known = set(self.owners) | self.aliases | BUILTINS
        return sorted(pair for pair in self.required if pair[1] not in known)


def _mod_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", value):
        raise ValueError("invalid mod ID")
    return value.lower()


def _ranges(value):
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(v, str) and len(v) <= 256 for v in values):
        raise ValueError("invalid version range")
    return tuple(values)


def _bundled_fabric(jar, entries):
    """Read one declared level only. Bound the amount decompressed, even for malformed mods."""
    if not isinstance(entries, list):
        raise TypeError("Invalid bundled JAR list")
    modules = {}
    budget = 16 * MAX_DESCRIPTOR
    for entry in entries[:128]:
        name = entry["file"]
        if name not in jar.NameToInfo or not name.endswith(".jar"):
            continue
        size = jar.getinfo(name).file_size
        if size > min(4 * MAX_DESCRIPTOR, budget):
            continue
        budget -= size
        with zipfile.ZipFile(io.BytesIO(jar.read(name))) as nested:
            info = nested.NameToInfo.get("fabric.mod.json")
            if info and info.file_size <= min(MAX_DESCRIPTOR, budget):
                budget -= info.file_size
                data = json.loads(nested.read(info))
                modules[_mod_id(data["id"])] = str(data.get("version", ""))
    return modules


def _descriptor(jar: zipfile.ZipFile, name: str) -> Descriptor:
    if jar.getinfo(name).file_size > MAX_DESCRIPTOR:
        raise ValueError("descriptor exceeds 1 MiB")
    raw = jar.read(name).decode("utf-8-sig")
    if name == "fabric.mod.json":
        data = json.loads(raw)
        owner = _mod_id(data["id"])
        aliases = data.get("provides", [])
        if not isinstance(aliases, list):
            raise ValueError("invalid provides list")
        dependencies = data.get("depends", {})
        if not isinstance(dependencies, dict):
            raise ValueError("invalid dependency list")
        return Descriptor(
            "fabric",
            {owner: str(data.get("version", ""))},
            {_mod_id(key) for key in aliases},
            {(owner, _mod_id(key)): _ranges(value) for key, value in dependencies.items()},
            {
                (owner, _mod_id(key)): _ranges(value)
                for key, value in data.get("breaks", {}).items()
            },
            _bundled_fabric(jar, data.get("jars", [])),
        )

    data = tomllib.loads(raw)
    versions = {_mod_id(mod["modId"]): str(mod.get("version", "")) for mod in data["mods"]}
    if not versions:
        raise ValueError("empty mods list")
    manifest = "META-INF/MANIFEST.MF"
    if manifest in jar.NameToInfo and jar.getinfo(manifest).file_size <= MAX_DESCRIPTOR:
        match = re.search(rb"(?m)^Implementation-Version: ([^\r\n]+)", jar.read(manifest))
        if match:
            for key, value in versions.items():
                if value == "${file.jarVersion}":
                    versions[key] = match[1].decode("utf-8", "replace")
    meta = Descriptor("neoforge" if "neoforge" in name else "forge", versions)
    for owner, deps in data.get("dependencies", {}).items():
        for dep in deps:
            if dep.get("side", "BOTH").upper() == "SERVER":
                continue
            key = (_mod_id(owner), _mod_id(dep["modId"]))
            spec = _ranges(dep.get("versionRange", "*"))
            if dep.get("type") == "incompatible":
                meta.breaks[key] = spec
            elif dep.get("mandatory", dep.get("type", "required") == "required"):
                meta.needs[key] = spec
    return meta


def inspect_jar(path: Path) -> tuple[list[Descriptor], list[str]]:
    descriptors, warnings = [], []
    try:
        with zipfile.ZipFile(path) as jar:
            formats = [name for name in DESCRIPTORS if name in jar.NameToInfo]
            if not formats:
                warnings.append(f"{path.name} — no recognized mod descriptor")
            for name in formats:
                try:
                    descriptors.append(_descriptor(jar, name))
                except ARCHIVE_ERRORS + (KeyError, TypeError, AttributeError):
                    warnings.append(f"{path.name} — unreadable {name}")
    except ARCHIVE_ERRORS:
        warnings.append(f"{path.name} — unreadable JAR")
    return descriptors, warnings


def mod_directory(folder: Path) -> Path:
    return (
        folder / "mods" if folder.name.lower() != "mods" and (folder / "mods").is_dir() else folder
    )


def scan_mods(folder: Path) -> Inventory:
    """Accept a client instance or its mods folder. Missing IDs are hints."""
    folder = mod_directory(folder)
    if not folder.is_dir():
        raise ValueError("Choose a mods folder or a Minecraft instance containing one.")
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".jar" and p.is_file())
    if not paths:
        raise ValueError("No .jar files found here. Choose the instance’s mods folder.")

    inventory = Inventory()
    for path in paths:
        labels = set()
        descriptors, warnings = inspect_jar(path)
        inventory.descriptors[path.name] = descriptors
        inventory.warnings.extend(warnings)
        for meta in descriptors:
            for mod_id in meta.versions:
                inventory.owners[mod_id].add(path.name)
            inventory.aliases.update(meta.aliases)
            inventory.aliases.update(meta.bundled)
            inventory.required.update(meta.needs)
            labels.update(meta.versions)
        inventory.files.append(f"{path.name}  ·  {', '.join(sorted(labels)) or 'unknown ID'}")
    return inventory


def class_providers(folder: Path | None, class_name: str) -> list[str]:
    """An exact entry indicates presence, not that its owner caused a crash."""
    if not folder or not folder.is_dir():
        return []
    entry = class_name.replace(".", "/") + ".class"
    found = []
    for path in folder.iterdir():
        if path.suffix.lower() != ".jar" or not path.is_file():
            continue
        try:
            with zipfile.ZipFile(path) as jar:
                if entry in jar.NameToInfo:
                    found.append(path.name)
        except ARCHIVE_ERRORS:
            continue
    return sorted(found)
