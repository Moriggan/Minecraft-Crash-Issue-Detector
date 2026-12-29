import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import repairs
from mod_scan import scan_mods
from modrinth import Modrinth, Package, digest, jar_name
from repair_plan import check_selection, make_plan, snapshot
from repairs import BACKUPS, apply_plan, read_restore, restore_backup
from reports import inventory_report
from version_rules import matches


def fabric(mid, version="1.0", **fields):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": mid, "version": version, **fields}))
    return stream.getvalue()


def release(project, version, filename, data, game="1.20.1", links=()):
    return {
        "project_id": project,
        "id": project + version.replace(".", ""),
        "version_number": version,
        "game_versions": [game],
        "loaders": ["fabric"],
        "version_type": "release",
        "status": "listed",
        "date_published": "2024-01-01",
        "dependencies": [
            {"dependency_type": kind, "project_id": pid, "version_id": vid}
            for kind, pid, vid in links
        ],
        "files": [
            {
                "primary": True,
                "filename": filename,
                "url": f"https://cdn.modrinth.com/data/{project}/versions/v/{filename}",
                "hashes": {"sha512": hashlib.sha512(data).hexdigest()},
                "size": len(data),
            }
        ],
    }


class Catalog:
    def __init__(self):
        self.versions = []
        self.data = {}
        self.downloads = []

    def add(self, project, version, name, data, **kwargs):
        entry = release(project, version, name, data, **kwargs)
        self.versions.append(entry)
        self.data[name] = data
        return entry

    def identify(self, hashes):
        return {
            v["files"][0]["hashes"]["sha512"]: v
            for v in self.versions
            if v["files"][0]["hashes"]["sha512"] in hashes
        }

    def releases(self, project, game, loader):
        return [
            v
            for v in self.versions
            if v["project_id"] == project and game in v["game_versions"] and loader in v["loaders"]
        ]

    def download(self, package, target):
        self.downloads.append(package.name)
        target.write_bytes(self.data[package.name])


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mods = self.root / "mods"
        self.mods.mkdir()
        self.api = Catalog()

    def install(self, project, name, data, **kwargs):
        (self.mods / name).write_bytes(data)
        self.api.add(project, "1.0", name, data, **kwargs)

    def sample(self):
        self.install(
            "base",
            "base.jar",
            fabric("base", depends={"lib": ">=2"}),
            links=[("required", "library", None)],
        )
        self.api.add("library", "2.0", "dependency.jar", fabric("lib", "2.0"))
        return make_plan(self.mods, "1.20.1", "fabric", self.api)

    def test_update_cannot_introduce_unlisted_missing_dependency(self):
        self.install("app", "app.jar", fabric("app"), game="1.19.2")
        self.api.add("app", "2", "new.jar", fabric("app", "2", depends={"helper": "*"}))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertEqual([c.kind for c in plan.changes], ["Update"])
        with self.assertRaisesRegex(ValueError, "Cannot verify helper"):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_install_checks_dependencies_inside_download(self):
        self.install("app", "app.jar", fabric("app"), links=[("required", "library", None)])
        self.api.add("library", "3", "new.jar", fabric("lib", "3", depends={"helper": "*"}))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertEqual([c.kind for c in plan.changes], ["Install"])
        with self.assertRaisesRegex(ValueError, "Cannot verify helper"):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_update_keeps_already_satisfied_peer_ranges(self):
        self.install("one", "one.jar", fabric("one", depends={"lib": ">=2"}))
        self.install("two", "two.jar", fabric("two", depends={"lib": "<3"}))
        self.install("lib", "lib.jar", fabric("lib"))
        self.api.add("lib", "3", "too-new.jar", fabric("lib", "3"))
        self.api.add("lib", "2", "fits.jar", fabric("lib", "2"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertEqual([c.target for c in plan.changes], ["fits.jar"])
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_corruption_during_staging_stops_before_swap(self):
        self.install("app", "app.jar", fabric("app"), game="1.19.2")
        self.api.add("app", "2", "new.jar", fabric("app", "2"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        download = self.api.download

        def damage_backup(package, target):
            download(package, target)
            original = next((self.root / BACKUPS).glob("*/originals/app.jar"))
            original.write_bytes(b"damaged")

        with patch.object(self.api, "download", damage_backup), self.assertRaisesRegex(
            ValueError, "Backup verification"
        ):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    @unittest.skipIf(repairs.os.name == "nt", "Windows uses a single rename")
    def test_failed_unlink_after_publish_does_not_leave_extra_mod(self):
        plan = self.sample()
        unlink = Path.unlink

        def fail_unlink(path, *args, **kwargs):
            if path.name == "dependency.jar" and path.parent.name == "staged":
                raise PermissionError("unable to unlink staging file")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_unlink), self.assertRaisesRegex(
            ValueError, "rolled back"
        ):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    @unittest.skipIf(repairs.os.name == "nt", "Windows uses a single rename")
    def test_failed_partial_move_cleanup_preserves_recovery_manifest(self):
        plan = self.sample()
        unlink = Path.unlink

        def fail_both(path, *args, **kwargs):
            if path.name == "dependency.jar":
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_both), self.assertRaisesRegex(
            RuntimeError, "needs attention"
        ):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        backup = next((self.root / BACKUPS).glob("*/manifest.json")).parent
        self.assertEqual(read_restore(backup).state, "applying")
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_failed_restore_can_be_retried(self):
        self.install("app", "old.jar", fabric("app"), game="1.19.2")
        self.api.add("app", "2", "new.jar", fabric("app", "2"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        applied = snapshot(self.mods)[0]
        move = repairs._move

        def fail_restore(src, dst):
            if dst == self.mods / "old.jar":
                raise PermissionError("locked")
            move(src, dst)

        with patch("repairs._move", fail_restore), self.assertRaisesRegex(ValueError, "rolled back"):
            restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], applied)
        self.assertEqual(read_restore(backup).state, "applied")
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_no_confirmation_no_writes_or_downloads(self):
        plan = self.sample()
        with self.assertRaisesRegex(ValueError, "Confirm"):
            apply_plan(plan, plan.changes, confirmed=False, client=self.api)
        self.assertFalse((self.root / BACKUPS).exists())
        self.assertFalse(self.api.downloads)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_backup_precedes_download_and_restore_leaves_other_files_alone(self):
        plan = self.sample()
        original_download = self.api.download

        def checked_download(package, target):
            backup = next((self.root / BACKUPS).glob("*/originals"))
            self.assertEqual(snapshot(backup)[0], plan.snapshot)
            self.assertEqual(snapshot(self.mods)[0], plan.snapshot)
            original_download(package, target)

        with patch.object(self.api, "download", checked_download):
            backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        unrelated = self.mods / "later.jar"
        unrelated.write_bytes(b"another mod")
        preview = read_restore(backup)
        with self.assertRaises(ValueError):
            restore_backup(preview, confirmed=False)
        self.assertTrue((self.mods / "dependency.jar").exists())
        restore_backup(preview, confirmed=True)
        self.assertFalse((self.mods / "dependency.jar").exists())
        self.assertEqual(unrelated.read_bytes(), b"another mod")
        with self.assertRaises(ValueError):
            read_restore(backup)

    def test_update_to_matching_range_and_follow_required_dependencies(self):
        self.install("app", "a.jar", fabric("a", depends={"lib": ">=2 <3"}))
        self.install("lib", "old.jar", fabric("lib"))
        self.api.add("lib", "3.0", "too-new.jar", fabric("lib", "3.0"))
        self.api.add(
            "lib",
            "2.0",
            "compatible.jar",
            fabric("lib", "2.0"),
            links=[("required", "extra", "extra13"), ("optional", "unused", None)],
        )
        self.api.add("extra", "1.4", "unwanted.jar", fabric("extra", "1.4"))
        self.api.add("extra", "1.3", "pinned.jar", fabric("extra", "1.3"))
        plan = make_plan(self.root, "1.20.1", "fabric", self.api)
        self.assertEqual([c.target for c in plan.changes], ["compatible.jar", "pinned.jar"])
        with self.assertRaisesRegex(ValueError, "requires"):
            check_selection(plan, plan.changes[:1])
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertFalse((self.mods / "old.jar").exists())
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_wrong_game_replacement_same_filename(self):
        self.install("mod", "mod.jar", fabric("mod"), game="1.19.2")
        self.api.add("mod", "2.0", "mod.jar", fabric("mod", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertEqual(plan.changes[0].kind, "Update")
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(digest(self.mods / "mod.jar"), plan.changes[0].package.sha512)
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_hard_conflict_not_soft_warning(self):
        (self.mods / "a.jar").write_bytes(fabric("a", breaks={"b": "<2"}, conflicts={"c": "*"}))
        (self.mods / "b.jar").write_bytes(fabric("b"))
        (self.mods / "c.jar").write_bytes(fabric("c"))
        plan = make_plan(self.root, "1.20.1", "fabric")
        self.assertEqual([c.old for c in plan.changes], ["b.jar"])
        self.assertIn("conflict with b", inventory_report(scan_mods(self.mods)).as_text())
        backup = apply_plan(plan, plan.changes, confirmed=True)
        self.assertEqual(digest(self.mods / "b.jar.disabled"), plan.snapshot["b.jar"])
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_duplicate_keeps_version_required_by_other_mod(self):
        for name, version in [("beta", "1.0"), ("alpha", "2.0")]:
            (self.mods / f"{name}.jar").write_bytes(fabric("api", version))
        (self.mods / "addon.jar").write_bytes(fabric("addon", depends={"api": "<2.0"}))
        plan = make_plan(self.root, "1.20.1", "fabric")
        self.assertEqual([c.old for c in plan.changes], ["alpha.jar"])

    def test_conflict_does_not_disable_required_mod(self):
        (self.mods / "a.jar").write_bytes(fabric("a", breaks={"b": "*"}))
        (self.mods / "b.jar").write_bytes(fabric("b"))
        (self.mods / "addon.jar").write_bytes(fabric("addon", depends={"b": "*", "a": "*"}))
        plan = make_plan(self.root, "1.20.1", "fabric")
        self.assertEqual(plan.changes, [])
        self.assertTrue(plan.notes)

    def test_stale_preview_is_rejected(self):
        plan = self.sample()
        (self.mods / "base.jar").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed after preview"):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertFalse(self.api.downloads)

    def test_corrupt_download_changes_nothing(self):
        plan = self.sample()
        self.api.data["dependency.jar"] = b"truncated"
        with self.assertRaisesRegex(ValueError, "verification failed"):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_wrong_mod_id_aborts_update(self):
        self.install("mod", "old.jar", fabric("mod"), game="1.19.2")
        self.api.add("mod", "2.0", "replacement.jar", fabric("another_mod", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        with self.assertRaisesRegex(ValueError, "mod ID"):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_existing_disabled_file_never_overwritten(self):
        (self.mods / "a.jar").write_bytes(fabric("a", breaks={"b": "*"}))
        (self.mods / "b.jar").write_bytes(fabric("b"))
        (self.mods / "b.jar.disabled").write_bytes(b"keep")
        plan = make_plan(self.mods, "1.20.1", "fabric")
        with self.assertRaisesRegex(ValueError, "overwritten"):
            apply_plan(plan, plan.changes, confirmed=True)
        self.assertEqual((self.mods / "b.jar.disabled").read_bytes(), b"keep")

    def test_backup_failure_stops_before_download(self):
        plan = self.sample()
        with patch("repairs._copy", side_effect=OSError("disk full")), self.assertRaisesRegex(
            OSError, "disk full"
        ):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertFalse(self.api.downloads)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_commit_failure_rolls_back_original_and_partial_additions(self):
        self.install("mod", "old.jar", fabric("mod"), game="1.19.2")
        self.api.add(
            "mod", "2.0", "upgrade.jar", fabric("mod", "2.0"), links=[("required", "lib", None)]
        )
        self.api.add("lib", "2.0", "second.jar", fabric("lib", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        move = repairs._move

        def fail_on_second(src, dst):
            if dst.name == "second.jar":
                raise PermissionError("locked by Minecraft")
            move(src, dst)

        with patch("repairs._move", fail_on_second), self.assertRaisesRegex(
            ValueError, "rolled back"
        ):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_interrupted_commit_recoverable_from_manifest(self):
        self.install("mod", "old.jar", fabric("mod"), game="1.19.2")
        self.api.add("mod", "2.0", "new.jar", fabric("mod", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        move = repairs._move

        def interrupt(src, dst):
            if dst.name == "new.jar":
                raise KeyboardInterrupt()
            move(src, dst)

        with patch("repairs._move", interrupt), self.assertRaises(KeyboardInterrupt):
            apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        backup = next((self.root / BACKUPS).glob("*/manifest.json")).parent
        restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual(snapshot(self.mods)[0], plan.snapshot)

    def test_restore_refuses_later_edits(self):
        plan = self.sample()
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        (self.mods / "dependency.jar").write_bytes(b"updated later")
        with self.assertRaisesRegex(ValueError, "protect your edits"):
            restore_backup(read_restore(backup), confirmed=True)
        self.assertEqual((self.mods / "dependency.jar").read_bytes(), b"updated later")

    def test_manifest_and_backup_corruption(self):
        self.install("mod", "old.jar", fabric("mod"), game="1.19.2")
        self.api.add("mod", "2.0", "new.jar", fabric("mod", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        backup = apply_plan(plan, plan.changes, confirmed=True, client=self.api)
        (backup / "originals" / "old.jar").write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "verification failed"):
            restore_backup(read_restore(backup), confirmed=True)
        self.assertTrue((self.mods / "new.jar").exists())
        manifest = backup / "manifest.json"
        data = json.loads(manifest.read_text(encoding="utf8"))
        data["after"]["../escape.jar"] = "0" * 128
        manifest.write_text(json.dumps(data), encoding="utf8")
        with self.assertRaises(ValueError):
            read_restore(backup)

    def test_unsupported_or_ambiguous_releases(self):
        self.install("mod", "old.jar", fabric("mod"), game="1.19.2")
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertFalse(plan.changes)
        self.assertTrue(plan.notes)
        metadata = self.api.versions[0]
        metadata["files"] *= 2
        with self.assertRaises(ValueError):
            Package.from_version(metadata)

    def test_declared_neoforge_conflict(self):
        for name, dep in [
            (
                "alpha",
                '[[dependencies.alpha]]\nmodId="beta"\ntype="incompatible"\nversionRange="[2,3)"',
            ),
            ("beta", ""),
        ]:
            with zipfile.ZipFile(self.mods / f"{name}.jar", "w") as jar:
                jar.writestr(
                    "META-INF/neoforge.mods.toml", f'[[mods]]\nmodId="{name}"\nversion="2.1"\n{dep}'
                )
        plan = make_plan(self.mods, "1.21.1", "neoforge")
        self.assertEqual([c.old for c in plan.changes], ["beta.jar"])

    def test_bundled_fabric_module_is_not_downloaded(self):
        entry = "META-INF/jars/screen.jar"
        data = {
            "id": "example",
            "depends": {"fabric-screen-api-v1": ">=1"},
            "jars": [{"file": entry}],
        }
        with zipfile.ZipFile(self.mods / "addon.jar", "w") as jar:
            jar.writestr("fabric.mod.json", json.dumps(data))
            jar.writestr(entry, fabric("fabric-screen-api-v1", "1.0"))
        self.assertFalse(scan_mods(self.mods).missing)
        with patch.object(self.api, "releases") as releases:
            plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
            self.assertFalse(plan.changes)
            releases.assert_not_called()

    def test_no_replacement_from_name_alone(self):
        (self.mods / "world.jar").write_bytes(fabric("world", depends={"minecraft": "1.18"}))
        self.api.add("world", "2.0", "world.jar", fabric("world", "2.0"))
        plan = make_plan(self.mods, "1.20.1", "fabric", self.api)
        self.assertFalse(plan.changes)
        self.assertIn("No unique project match", " ".join(plan.notes))

    def test_catalog_ignores_unknown_or_unverified_hash(self):
        version = release("real", "1.0", "real.jar", b"data")
        wrong = "f" * 128
        client = Modrinth()
        with patch.object(client, "_json", return_value={wrong: version}):
            self.assertEqual(client.identify([wrong]), {})


class CatalogTests(unittest.TestCase):
    def test_unsafe_destinations_rejected(self):
        for name in [
            "../evil.jar",
            "C:bad.jar",
            r"..\bad.jar",
            "CON.jar",
            "evil.jar.exe",
            "tool.jar:ad.jar",
            "NUL .jar",
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                jar_name(name)
        pkg = Package.from_version(release("real", "1.0", "real.jar", b"data"))
        for url in [
            "https://example.com/download.jar",
            "http://cdn.modrinth.com/data/real/versions/test/x.jar",
            "https://cdn.modrinth.com/data/other/versions/v/other.jar",
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                replace(pkg, url=url).validate()

    def test_release_filter(self):
        version = release("real", "1.0", "real.jar", b"file")
        rows = [
            version,
            {**version, "loaders": ["forge"]},
            {**version, "game_versions": ["1.19"]},
            {**version, "version_type": "beta"},
            {**version, "project_id": "wrong"},
        ]
        api = Modrinth()
        with patch.object(api, "_json", return_value=rows):
            self.assertEqual(api.releases("real", "1.20.1", "fabric"), [version])

    def test_common_ranges(self):
        for version, rule, expected in [
            ("1.20-2.16.41", "[1.20-2.16.26,]", True),
            ("1.20.4", "[1.20,1.20.4)", False),
            ("2.4.0", "^2.2", True),
            ("2.4", "~2.3", False),
            ("1.19.4", "1.19.x", True),
            ("2.5", ">=2 <3", True),
            ("1.0-beta", ">=1.0", None),
            ("1.20.1", ">=1.19.4-", True),
        ]:
            with self.subTest(version=version, rule=rule):
                self.assertIs(matches(version, (rule,)), expected)
