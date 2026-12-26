"""Inspect mod IDs and dependencies without executing or extracting JARs."""

from __future__ import annotations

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
class Inventory:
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


def _descriptor(jar: zipfile.ZipFile, name: str):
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
        requires = {(owner, _mod_id(key)) for key in dependencies}
        return {owner}, {_mod_id(key) for key in aliases}, requires

    data = tomllib.loads(raw)
    ids = {_mod_id(mod["modId"]) for mod in data["mods"]}
    if not ids:
        raise ValueError("empty mods list")
    required = set()
    for owner, deps in data.get("dependencies", {}).items():
        for dep in deps:
            mandatory = dep.get("mandatory", dep.get("type", "required") == "required")
            if mandatory and dep.get("side", "BOTH").upper() != "SERVER":
                required.add((_mod_id(owner), _mod_id(dep["modId"])))
    return ids, set(), required


def scan_mods(folder: Path) -> Inventory:
    """Accept a client instance or its mods folder. Missing IDs are hints."""
    if (folder / "mods").is_dir():
        folder = folder / "mods"
    if not folder.is_dir():
        raise ValueError("Choose a mods folder or a Minecraft instance containing one.")
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".jar" and p.is_file())
    if not paths:
        raise ValueError("No .jar files found here. Choose the instance’s mods folder.")

    inventory = Inventory()
    for path in paths:
        labels = set()
        try:
            with zipfile.ZipFile(path) as jar:
                formats = [name for name in DESCRIPTORS if name in jar.NameToInfo]
                if not formats:
                    inventory.warnings.append(f"{path.name} — no recognized mod descriptor")
                for name in formats:
                    try:
                        ids, aliases, required = _descriptor(jar, name)
                    except ARCHIVE_ERRORS + (KeyError, TypeError, AttributeError):
                        inventory.warnings.append(f"{path.name} — unreadable {name}")
                        continue
                    for mod_id in ids:
                        inventory.owners[mod_id].add(path.name)
                    inventory.aliases.update(aliases)
                    inventory.required.update(required)
                    labels.update(ids)
        except ARCHIVE_ERRORS:
            inventory.warnings.append(f"{path.name} — unreadable JAR")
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
