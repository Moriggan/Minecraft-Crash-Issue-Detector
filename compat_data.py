"""Generate deterministic data-only mods for narrow, observable recipe mismatches."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from mod_scan import ARCHIVE_ERRORS, Descriptor

PACK_FORMAT = {"1.20": 15, "1.20.1": 15, "1.21": 48, "1.21.1": 48}
ITEM = re.compile(r"[a-z0-9_-]{1,64}:[a-z0-9_-]+(?:/[a-z0-9_-]+)*")
METAL = re.compile(r"(?:c|forge):(ingots|nuggets|dusts|plates|gems)/([a-z0-9_]{1,48})")
FLAT = re.compile(r"c:([a-z0-9_]{1,48})_(ingots|nuggets|dusts|plates|gems)")
MAX_JSON = 128 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 40000


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _item(value):
    return isinstance(value, str) and len(value) <= 165 and ITEM.fullmatch(value)


def _equivalents(tag):
    match = METAL.fullmatch(tag)
    if match:
        kind, material = match.groups()
    elif match := FLAT.fullmatch(tag):
        material, kind = match.groups()
    else:
        return set()
    return {f"c:{kind}/{material}", f"forge:{kind}/{material}", f"c:{material}_{kind}"} - {tag}


@dataclass(frozen=True)
class DataPatch:
    mod_id: str
    content: bytes

    @property
    def name(self):
        return self.mod_id + ".jar"

    @property
    def sha512(self):
        return hashlib.sha512(self.content).hexdigest()

    @property
    def size(self):
        return len(self.content)


def _archive(loader, game, files):
    """All paths and JSON are built here. No source resources or Java classes are copied."""
    fingerprint = _json([loader, game, files])
    identity = "mcd_compat_" + hashlib.sha256(fingerprint).hexdigest()[:16]
    label = "Crash Detector compatibility data"
    entries = {
        "pack.mcmeta": _json({"pack": {"pack_format": PACK_FORMAT[game], "description": label}})
    }
    if loader == "fabric":
        entries["fabric.mod.json"] = _json(
            {
                "schemaVersion": 1,
                "id": identity,
                "version": "1.0.0",
                "name": label,
                "environment": "*",
                "depends": {"minecraft": game},
            }
        )
    else:
        if loader == "neoforge":
            descriptor, version, required = "neoforge.mods.toml", "1", 'type="required"'
        else:
            descriptor, required = "mods.toml", "mandatory=true"
            version = {"1.20": "46", "1.20.1": "47", "1.21": "51", "1.21.1": "52"}[game]
        entries["META-INF/" + descriptor] = (
            f'modLoader="lowcodefml"\nloaderVersion="[{version},)"\nlicense="MIT"\n'
            f'[[mods]]\nmodId="{identity}"\nversion="1.0.0"\ndisplayName="{label}"\n'
            f'[[dependencies.{identity}]]\nmodId="minecraft"\n{required}\n'
            f'versionRange="[{game}]"\nordering="NONE"\nside="BOTH"\n'
        ).encode()
    for name, value in files.items():
        entries[name.replace("{id}", identity)] = _json(value)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as jar:
        for path in sorted(entries):
            jar.writestr(zipfile.ZipInfo(path), entries[path])
    return DataPatch(identity, output.getvalue())


def _ingredients(recipe):
    """Consider only plain vanilla crafting recipes with no conditions or custom serializers."""
    if set(recipe) - {
        "type",
        "key",
        "pattern",
        "ingredients",
        "category",
        "result",
        "group",
        "show_notification",
    }:
        return []
    kind = recipe.get("type")
    if kind == "minecraft:crafting_shapeless":
        ingredients = recipe.get("ingredients")
        if isinstance(ingredients, list) and 0 < len(ingredients) <= 9:
            return ingredients
    if kind == "minecraft:crafting_shaped":
        pattern, key = recipe.get("pattern"), recipe.get("key")
        if (
            isinstance(pattern, list)
            and 0 < len(pattern) <= 3
            and isinstance(key, dict)
            and all(isinstance(row, str) and 0 < len(row) <= 3 for row in pattern)
            and len(set(map(len, pattern))) == 1
            and set("".join(pattern)) - {" "} == set(key)
        ):
            return [key[ch] for row in pattern for ch in row if ch != " "]
    return []


def _result(recipe, modern):
    result = recipe.get("result")
    if not modern and recipe.get("type") == "minecraft:stonecutting":
        item, count = result, recipe.get("count", 1)
    elif isinstance(result, dict):
        key = "id" if modern else "item"
        if set(result) - {key, "count"}:
            return None
        item, count = result.get(key), result.get("count", 1)
    else:
        return None
    if _item(item) and type(count) is int and 1 <= count <= 64:
        return item, count
    return None


def _cut(item, output, modern):
    result, count = output
    data = {"type": "minecraft:stonecutting", "ingredient": {"item": item}}
    if modern:
        data["result"] = {"id": result, "count": count}
    else:
        data.update(result=result, count=count)
    return data


class RecipeIndex:
    def __init__(self, game):
        self.modern = PACK_FORMAT[game] == 48
        self.recipes = "recipe" if self.modern else "recipes"
        self.tags = "tags/item" if self.modern else "tags/items"
        self.defined = defaultdict(set)
        self.sources = set()
        self.wanted = defaultdict(set)
        self.crafts = defaultdict(list)
        self.cuts = set()
        self.recipe_ids = set()
        self.overridden = set()
        self.remaining = MAX_BYTES
        self.count = MAX_FILES

    def add(self, path: Path, meta: Descriptor):
        with zipfile.ZipFile(path) as jar:
            for info in jar.infolist():
                name = info.filename
                if not name.startswith("data/") or not name.endswith(".json"):
                    continue
                parts = name[:-5].split("/", 2)
                if len(parts) != 3:
                    continue
                _, ns, resource = parts
                is_tag = resource.startswith(self.tags + "/")
                if is_tag:
                    tag = ns + ":" + resource[len(self.tags) + 1 :]
                    if not _equivalents(tag):
                        continue
                    self.defined[tag].add(path.name)
                elif not resource.startswith(self.recipes + "/"):
                    continue
                else:
                    if name in self.recipe_ids:
                        self.overridden.add(name)
                    self.recipe_ids.add(name)
                self.remaining -= info.file_size
                self.count -= 1
                if self.remaining < 0 or self.count < 0 or info.file_size > MAX_JSON:
                    raise ValueError("Recipe scan limits reached.")
                obj = json.loads(jar.read(info))
                if not isinstance(obj, dict):
                    continue
                if is_tag:
                    values = obj.get("values")
                    if (
                        isinstance(values, list)
                        and values
                        and all(_item(i) for i in values)
                        and not obj.get("replace")
                        and set(obj) <= {"values", "replace"}
                    ):
                        self.sources.add(tag)
                    continue
                output = _result(obj, self.modern)
                if obj.get("type") == "minecraft:stonecutting":
                    ing = obj.get("ingredient")
                    if isinstance(ing, dict) and _item(ing.get("item")) and output:
                        self.cuts.add((ing["item"], output))
                    continue
                ingredients = _ingredients(obj)
                if (
                    not output
                    or not ingredients
                    or not all(isinstance(i, dict) for i in ingredients)
                ):
                    continue
                for ing in ingredients:
                    tag = ing.get("tag")
                    if set(ing) == {"tag"} and isinstance(tag, str) and _equivalents(tag):
                        self.wanted[tag].add((path.name, name))
                if len(ingredients) != 1 or set(ingredients[0]) != {"item"}:
                    continue
                item = ingredients[0]["item"]
                if _item(item) and output[0].split(":")[0] in meta.versions and output[0] != item:
                    self.crafts[item].append((path.name, name, output))

    def suggestions(self):
        for target, requests in sorted(self.wanted.items()):
            candidates = _equivalents(target) & self.defined.keys()
            if target in self.defined or len(candidates) != 1:
                continue
            source = next(iter(candidates))
            owners = self.defined[source]
            if len(owners) != 1 or source not in self.sources:
                continue
            supplier = next(iter(owners))
            consumers = sorted(
                {f for f, key in requests if key not in self.overridden and f != supplier}
            )
            if not consumers:
                continue
            namespace, name = target.split(":")
            path = f"data/{namespace}/{self.tags}/{name}.json"
            alias = {"replace": False, "values": [{"id": "#" + source, "required": False}]}
            reason = f"Recipes need the missing tag #{target}. Link it to #{source} so those items can be used."
            yield (supplier, *consumers), reason, {path: alias}

        for item, recipes in sorted(self.crafts.items()):
            choices = [(name, out) for name, key, out in recipes if key not in self.overridden]
            if (
                len(choices) != 2
                or choices[0][0] == choices[1][0]
                or choices[0][1][0] == choices[1][1][0]
            ):
                continue
            files = {}
            for i, (_, output) in enumerate(choices):
                if (item, output) not in self.cuts:
                    path = f"data/{{id}}/{self.recipes}/choice_{i}.json"
                    files[path] = _cut(item, output, self.modern)
            if files:
                results = " or ".join(f"{count} × {name}" for _, (name, count) in choices)
                reason = f"Both recipes use 1 × {item}. Add stonecutter choices for {results}. Original crafting recipes stay intact."
                yield tuple(c[0] for c in choices), reason, files


def data_patches(folder, game, loader, mods, notes):
    if game not in PACK_FORMAT or (loader == "neoforge" and PACK_FORMAT[game] == 15):
        return
    index = RecipeIndex(game)
    try:
        for filename, meta in sorted(mods.items()):
            index.add(folder / filename, meta)
    except ARCHIVE_ERRORS + (KeyError, TypeError, OverflowError):
        notes.append(
            f"Could not safely index recipe data in {filename}. Local patch generation skipped."
        )
        return
    for i, (pair, reason, files) in enumerate(index.suggestions()):
        if i >= 40:
            notes.append("Only the first 40 recipe fixes are shown. Preview again after applying.")
            break
        yield pair, reason, _archive(loader, game, files)
