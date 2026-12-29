"""Regression tests for reversible compatibility changes. No network or game required."""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from test_repairs import Catalog, fabric

from compatibility import CONTINUITY, FABRIC_API, INDIUM, SODIUM
from mod_scan import inspect_jar
from repair_plan import check_selection, make_plan, snapshot
from repairs import BACKUPS, apply_plan, read_restore, restore_backup


def data_mod(folder, name, resources, loader="forge"):
    path = folder / (name + ".jar")
    with zipfile.ZipFile(path, "w") as jar:
        if loader == "fabric":
            jar.writestr("fabric.mod.json", json.dumps({"id": name, "version": "1.0"}))
        else:
            entry = "neoforge.mods.toml" if loader == "neoforge" else "mods.toml"
            jar.writestr("META-INF/" + entry, f'[[mods]]\nmodId="{name}"\nversion="1.0"')
        for key, value in resources.items():
            jar.writestr("data/" + key + ".json", json.dumps(value))
    return path


def crafting(ingredient, output, modern=False, **kwargs):
    return {
        "type": "minecraft:crafting_shapeless",
        "ingredients": [ingredient],
        "result": {("id" if modern else "item"): output, "count": 2},
        **kwargs,
    }


def tag_pair(folder, loader="forge", modern=False):
    tags = "tags/item" if modern else "tags/items"
    recipes = "recipe" if modern else "recipes"
    data_mod(folder, "ore", {"forge/" + tags + "/ingots/tin": {"values": ["ore:tin"]}}, loader)
    data_mod(
        folder,
        "tools",
        {"tools/" + recipes + "/nails": crafting({"tag": "c:tin_ingots"}, "tools:nails", modern)},
        loader,
    )


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "mods"
        self.folder.mkdir()
        self.api = Catalog()

    def preview(self, game="1.20.1", loader="forge", **options):
        return make_plan(self.folder, game, loader, **options)

    def assert_reversible(self, plan):
        (patch_change,) = plan.changes
        self.assertEqual(patch_change.kind, "Generate")
        with patch("repairs.Modrinth", side_effect=AssertionError("offline")):
            backup = apply_plan(plan, [patch_change], confirmed=True)
        self.assertEqual(snapshot(backup / "originals")[0], plan.snapshot)
        path = self.folder / patch_change.target
        self.assertEqual(path.read_bytes(), patch_change.payload.content)
        descriptors, warnings = inspect_jar(path)
        self.assertFalse(warnings)
        self.assertEqual(descriptors[0].loader, plan.loader)
        self.assertFalse(self.preview(plan.game, plan.loader).changes)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)
        self.assertFalse(path.exists())

    def test_generate_tag_is_repeatable_and_requires_consent(self):
        tag_pair(self.folder)
        plan = self.preview()
        (change,) = plan.changes
        self.assertEqual(change.compatibility.members, ("ore.jar", "tools.jar"))
        self.assertEqual(change, self.preview().changes[0])
        self.assertFalse(self.preview(compatibility=False).changes)
        with self.assertRaisesRegex(ValueError, "Confirm"):
            apply_plan(plan, [change], confirmed=False)
        self.assertFalse((self.folder.parent / BACKUPS).exists())
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)
        with zipfile.ZipFile(io.BytesIO(change.payload.content)) as jar:
            name = "data/c/tags/items/tin_ingots.json"
            self.assertEqual(set(jar.namelist()), {"META-INF/mods.toml", "pack.mcmeta", name})
            self.assertIn(b"lowcodefml", jar.read("META-INF/mods.toml"))
            self.assertEqual(json.loads(jar.read("pack.mcmeta"))["pack"]["pack_format"], 15)
            self.assertEqual(
                json.loads(jar.read(name)),
                {"replace": False, "values": [{"id": "#forge:ingots/tin", "required": False}]},
            )
        self.assert_reversible(plan)

    def test_neoforge_modern_resources(self):
        tag_pair(self.folder, "neoforge", True)
        plan = self.preview("1.21.1", "neoforge")
        with zipfile.ZipFile(io.BytesIO(plan.changes[0].payload.content)) as jar:
            self.assertIn("data/c/tags/item/tin_ingots.json", jar.namelist())
            self.assertIn("META-INF/neoforge.mods.toml", jar.namelist())
            self.assertEqual(json.loads(jar.read("pack.mcmeta"))["pack"]["pack_format"], 48)
        self.assert_reversible(plan)

    def test_fabric_requires_resources_and_has_no_entrypoint(self):
        tag_pair(self.folder, "fabric")
        self.assertFalse(self.preview(loader="fabric").changes)
        (self.folder / "resources.jar").write_bytes(fabric("fabric-resource-loader-v0"))
        plan = self.preview(loader="fabric")
        with zipfile.ZipFile(io.BytesIO(plan.changes[0].payload.content)) as jar:
            self.assertNotIn("entrypoints", json.loads(jar.read("fabric.mod.json")))
        self.assert_reversible(plan)

    def test_generate_cannot_remove_last_fabric_resource_loader(self):
        tag_pair(self.folder, "fabric")
        (self.folder / "resources.jar").write_bytes(fabric("fabric-resource-loader-v0"))
        (self.folder / "other.jar").write_bytes(
            fabric("other", breaks={"fabric-resource-loader-v0": "*"})
        )
        plan = self.preview(loader="fabric")
        self.assertEqual([c.kind for c in plan.changes], ["Generate", "Disable"])
        with self.assertRaisesRegex(ValueError, "Fabric API"):
            apply_plan(plan, plan.changes, confirmed=True)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_existing_empty_tag_and_unknown_format_are_respected(self):
        tag_pair(self.folder)
        self.assertFalse(self.preview(game="1.20.4").changes)
        data_mod(self.folder, "existing", {"c/tags/items/tin_ingots": {"values": []}})
        self.assertFalse(self.preview().changes)

    def test_ambiguous_alias_and_nested_source_are_skipped(self):
        tag_pair(self.folder)
        extra = data_mod(self.folder, "alt", {"c/tags/items/ingots/tin": {"values": ["alt:tin"]}})
        self.assertFalse(self.preview().changes)
        extra.unlink()
        data_mod(self.folder, "ore", {"forge/tags/items/ingots/tin": {"values": ["#c:tin_ingots"]}})
        self.assertFalse(self.preview().changes)

    def test_recipe_limit_fails_closed(self):
        tag_pair(self.folder)
        with patch("compat_data.MAX_FILES", 1):
            plan = self.preview()
        self.assertFalse(plan.changes)
        self.assertTrue(any("index recipe data" in note for note in plan.notes))

    def test_changed_source_invalidates_generation(self):
        tag_pair(self.folder)
        plan = self.preview()
        (self.folder / "ore.jar").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            apply_plan(plan, plan.changes, confirmed=True)
        self.assertFalse((self.folder / plan.changes[0].target).exists())

    def recipe_pair(self, modern=False, **options):
        prefix = "recipe" if modern else "recipes"
        ingredient = {"item": "minecraft:stone"}
        data_mod(
            self.folder,
            "stonework",
            {
                "stonework/" + prefix + "/brick": crafting(
                    ingredient, "stonework:brick", modern, **options
                )
            },
        )
        data_mod(
            self.folder,
            "sculpture",
            {
                "sculpture/" + prefix + "/bust": {
                    "type": "minecraft:crafting_shaped",
                    "key": {"A": ingredient},
                    "pattern": ["A"],
                    "result": {("id" if modern else "item"): "sculpture:bust"},
                }
            },
        )

    def test_stonecutter_offers_both_results_with_their_counts(self):
        self.recipe_pair()
        plan = self.preview()
        with zipfile.ZipFile(io.BytesIO(plan.changes[0].payload.content)) as jar:
            recipes = [json.loads(jar.read(name)) for name in jar.namelist() if "/recipes/" in name]
            self.assertEqual(
                {(r["result"], r["count"]) for r in recipes},
                {("sculpture:bust", 1), ("stonework:brick", 2)},
            )
            self.assertTrue(
                all(
                    r["type"] == "minecraft:stonecutting"
                    and r["ingredient"] == {"item": "minecraft:stone"}
                    for r in recipes
                )
            )
        self.assert_reversible(plan)

    def test_modern_stonecutter_keeps_existing_route(self):
        self.recipe_pair(True)
        data_mod(
            self.folder,
            "other",
            {
                "other/recipe/cut": {
                    "type": "minecraft:stonecutting",
                    "ingredient": {"item": "minecraft:stone"},
                    "result": {"id": "sculpture:bust", "count": 1},
                }
            },
        )
        plan = self.preview("1.21.1")
        with zipfile.ZipFile(io.BytesIO(plan.changes[0].payload.content)) as jar:
            (recipe,) = [
                json.loads(jar.read(name)) for name in jar.namelist() if "/recipe/" in name
            ]
            self.assertEqual(recipe["result"], {"id": "stonework:brick", "count": 2})
        self.assert_reversible(plan)

    def test_no_bypassing_conditions_or_overrides(self):
        self.recipe_pair(conditions=[{"type": "forge:mod_loaded", "modid": "third"}])
        self.assertFalse(self.preview().changes)
        self.recipe_pair()
        data_mod(self.folder, "other", {"sculpture/recipes/bust": {}})
        self.assertFalse(self.preview().changes)

    def install(self, project, key, version, **meta):
        data = fabric(key, version, **meta)
        filename = key + ".jar"
        (self.folder / filename).write_bytes(data)
        return self.api.add(project, version, filename, data)

    def online(self, **kwargs):
        return self.preview(loader="fabric", client=self.api, **kwargs)

    def bounded_pair(self, actual="2.0", **options):
        self.install("ProjectA", "alpha", "1.0", breaks={"bravo": "<2.0"})
        self.install("ProjectB", "bravo", "1.5")
        self.api.add("ProjectB", "2.0", "new.jar", fabric("bravo", actual, **options))

    def test_version_match_precedes_exclusive_disable(self):
        self.bounded_pair()
        plan = self.online()
        fix, disable = plan.changes
        self.assertEqual((fix.kind, disable.kind), ("Match", "Disable"))
        self.assertEqual([c.kind for c in self.online(compatibility=False).changes], ["Disable"])
        with self.assertRaisesRegex(ValueError, "same installed mod"):
            check_selection(plan, [fix, disable])
        backup = apply_plan(plan, [fix], confirmed=True, client=self.api)
        self.assertEqual(set(snapshot(self.folder)[0]), {"alpha.jar", "new.jar"})
        self.assertFalse(self.online().changes)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_actual_version_checked_before_swap(self):
        self.bounded_pair(actual="unknown")
        plan = self.online()
        with self.assertRaisesRegex(ValueError, "actual version"):
            apply_plan(plan, [plan.changes[0]], confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_new_missing_library_prevents_swap(self):
        self.bounded_pair(depends={"missing": "*"})
        plan = self.online()
        with self.assertRaisesRegex(ValueError, "Cannot verify missing"):
            apply_plan(plan, [plan.changes[0]], confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_no_matching_version_against_another_requirement(self):
        self.bounded_pair()
        self.install("ProjectC", "charlie", "1.0", depends={"bravo": "<2.0"})
        self.assertFalse(any(c.kind == "Match" for c in self.online().changes))

    def test_pinned_catalog_conflict_skips_other_blocked_builds(self):
        peer = self.install("ProjectA", "alpha", "1.0")
        old = self.install("ProjectB", "bravo", "1.0")
        blocked = self.api.add("ProjectB", "3.0", "bad.jar", fabric("bravo", "3.0"))
        self.api.add("ProjectB", "2.0", "good.jar", fabric("bravo", "2.0"))
        peer["dependencies"] = [
            {"dependency_type": "incompatible", "project_id": "ProjectB", "version_id": v["id"]}
            for v in (old, blocked)
        ]
        plan = self.online()
        self.assertEqual(plan.changes[0].kind, "Match")
        self.assertEqual(plan.changes[0].target, "good.jar")
        backup = apply_plan(plan, [plan.changes[0]], confirmed=True, client=self.api)
        self.assertFalse(self.online().changes)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_catalog_conflict_without_version_does_not_propose_match(self):
        peer = self.install("ProjectA", "alpha", "1.0")
        self.install("ProjectB", "bravo", "1.0")
        self.api.add("ProjectB", "2.0", "good.jar", fabric("bravo", "2.0"))
        peer["dependencies"] = [
            {"dependency_type": "incompatible", "project_id": "ProjectB", "version_id": None}
        ]
        self.assertEqual([c.kind for c in self.online().changes], ["Disable"])

    def test_unconditional_break_is_never_bypassed(self):
        self.bounded_pair()
        self.install("ProjectC", "charlie", "1.0", breaks={"bravo": "*"})
        self.assertFalse(any(c.kind == "Match" for c in self.online().changes))

    def rendering(self, version="0.5.11", pin=True, project=SODIUM):
        build = self.install(project, "sodium", version)
        self.install(CONTINUITY, "continuity", "3.0")
        self.install(FABRIC_API, "fabric-api", "0.92")
        self.api.add(
            INDIUM,
            "1.0.36",
            "indium.jar",
            fabric("indium", "1.0.36"),
            links=[("required", SODIUM, build["id"] if pin else None)],
        )

    def test_exact_sodium_build_with_continuity(self):
        self.rendering()
        plan = self.online()
        (fix,) = plan.changes
        self.assertEqual(fix.kind, "Bridge")
        self.assertEqual(fix.package.project, INDIUM)
        self.assertFalse(self.api.downloads)
        backup = apply_plan(plan, [fix], confirmed=True, client=self.api)
        self.assertFalse(self.online().changes)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.folder)[0], plan.snapshot)

    def test_no_bridge_for_unpinned_build(self):
        self.rendering(pin=False)
        self.assertFalse(self.online().changes)

    def test_no_bridge_for_newer_sodium(self):
        self.rendering("0.6.0")
        self.assertFalse(self.online().changes)

    def test_no_bridge_for_lookalike(self):
        self.rendering(project="Copy")
        self.assertFalse(self.online().changes)
