import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from mod_scan import MAX_DESCRIPTOR, scan_mods
from reports import inventory_report


class ModTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mods = Path(temp.name) / "mods"
        self.mods.mkdir()

    def jar(self, filename, entries):
        with zipfile.ZipFile(self.mods / filename, "w") as jar:
            for name, contents in entries.items():
                jar.writestr(name, contents)

    def test_duplicates_use_ids_not_filenames(self):
        for filename, mod_id in [
            ("foo-one.jar", "first"),
            ("foo-two.JAR", "second"),
            ("renamed.jar", "first"),
        ]:
            self.jar(filename, {"fabric.mod.json": json.dumps({"id": mod_id})})
        result = scan_mods(self.mods.parent)
        self.assertEqual(result.duplicates, {"first": ["foo-one.jar", "renamed.jar"]})
        self.assertIn("Duplicate first", inventory_report(result).as_text())

    def test_fabric_provides_and_required_dependencies(self):
        self.jar(
            "extra.jar",
            {
                "fabric.mod.json": json.dumps(
                    {
                        "id": "addon",
                        "depends": {
                            "missing": "*",
                            "virtual": "*",
                            "fabricloader": "*",
                            "java": "*",
                        },
                        "suggests": {"suggested": "*"},
                        "recommends": {"optional": "*"},
                    }
                )
            },
        )
        self.jar("library.jar", {"fabric.mod.json": '{"id":"base","provides":["virtual"]}'})
        result = scan_mods(self.mods)
        self.assertEqual(result.missing, [("addon", "missing")])
        self.assertIn("addon requires missing", inventory_report(result).as_text())

    def test_forge_multi_mod_and_neoforge(self):
        self.jar(
            "forge.jar",
            {
                "META-INF/mods.toml": """
[[mods]]
modId = "example"
[[mods]]
modId = "utils"
[[dependencies.example]]
modId = "utils"
mandatory = true
[[dependencies.example]]
modId = "server_lib"
mandatory = true
side = "SERVER"
[[dependencies.example]]
modId = "optional_lib"
mandatory = false
[[dependencies.example]]
modId = "required_lib"
mandatory = true
"""
            },
        )
        self.jar(
            "neo.jar",
            {
                "META-INF/neoforge.mods.toml": """
[[mods]]
modId = "newmod"
[[dependencies.newmod]]
modId = "optional"
type = "optional"
[[dependencies.newmod]]
modId = "required"
[[dependencies.newmod]]
modId = "other"
type = "incompatible"
"""
            },
        )
        self.assertEqual(
            scan_mods(self.mods).missing, [("example", "required_lib"), ("newmod", "required")]
        )

    def test_one_jar_multiple_descriptors(self):
        self.jar(
            "hybrid.jar",
            {
                "fabric.mod.json": '{"id":"multi"}',
                "META-INF/mods.toml": '[[mods]]\nmodId="multi"',
            },
        )
        result = scan_mods(self.mods)
        self.assertFalse(result.duplicates)
        self.assertEqual(len(result.files), 1)

    def test_invalid_jars_do_not_hide_findings(self):
        (self.mods / "broken.jar").write_bytes(b"not a zip")
        (self.mods / "disabled.jar.disabled").write_bytes(b"disabled")
        self.jar("nodata.jar", {"info.txt": ""})
        self.jar("bad.jar", {"fabric.mod.json": '{"id":"test","depends":[]}'})
        self.jar("bad-toml.jar", {"META-INF/mods.toml": "invalid!"})
        self.jar("huge.jar", {"fabric.mod.json": " " * (MAX_DESCRIPTOR + 1)})
        self.jar("valid.jar", {"fabric.mod.json": '{"id":"valid"}'})
        result = scan_mods(self.mods)
        self.assertEqual(len(result.files), 6)
        self.assertEqual(len(result.warnings), 5)
        self.assertEqual(result.owners["valid"], {"valid.jar"})
        self.assertNotIn("No obvious issues", inventory_report(result).title)

    def test_empty_folder(self):
        with self.assertRaisesRegex(ValueError, "No .jar"):
            scan_mods(self.mods)
