import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from diagnostics import NO_RESULT, analyze_log, analyze_path
from reports import newest_report, read_log


class DiagnosisTests(unittest.TestCase):
    def test_block_crash_prefers_frame_to_first_listed_suspect(self):
        report = analyze_log("""---- Minecraft Crash Report ----
Description: Encountered exception while building chunk meshes
java.lang.NullPointerException: Renderer not initialized
    at org.example.posts.Renderer.renderPole(Renderer.java:44) ~[posts-forge-1.jar%2312!/:?]
-- Head --
Suspected Mods:
    Helper Library (helper), Version: 4.5
    Sign Posts (posts), Version: 1.0
-- Block being rendered --
    Block: Block{posts:wall_pole}[facing=north]
    Block location: World: (-5,64,12), Section: (0,0,0)
-- System Details --
    Minecraft Version: 1.20.1
    Java Version: 17.0.2, Example
    Forge: net.minecraftforge:47.1.0
""")
        facts = dict(report.facts)
        self.assertEqual(report.title, "Block rendering failed")
        self.assertEqual(facts["Check first"], "Sign Posts 1.0")
        self.assertEqual(facts["Position"], "-5, 64, 12")
        self.assertEqual(facts["Block"], "posts:wall_pole")
        self.assertEqual(facts["Loader"], "Forge 47.1.0")
        self.assertEqual(facts["Java"], "17.0.2")
        self.assertIn("Renderer.java:44", report.as_text())
        self.assertIn("Helper Library", report.as_text())
        self.assertNotIn("64", report.search)

    def test_nested_cause_and_transformer_id(self):
        report = analyze_log("""java.lang.RuntimeException: loading
at example.Outer.run(Outer.java:2) ~[wrapper-1.0.jar:?]
Caused by: java.lang.NoSuchMethodError: 'void lib.Call.go()'
at TRANSFORMER/actual_mod@1.2/com.client.Render.draw(Render.java:12)
""")
        self.assertEqual(report.title, "NoSuchMethodError")
        self.assertEqual(dict(report.facts)["Check first"], "actual_mod")
        self.assertNotIn("wrapper", report.as_text())

    def test_jar_name_mapped_to_declared_id(self):
        report = analyze_log("""java.lang.VerifyError: bad frame
at com.other.Draw.method(Draw.java:1) ~[different-name-123.jar%234!/:?]
different-name-123.jar | Name of Mod | real_id | 1.2 | DONE
""")
        self.assertEqual(dict(report.facts)["Check first"], "real_id")

    def test_hyphenated_mod_and_no_installed_mod_folder(self):
        report = analyze_log(
            "java.lang.NullPointerException\n at test.Foo.go(Foo.java:4) ~[more-trees-2.0.jar:?]"
        )
        self.assertEqual(dict(report.facts)["Check first"], "more-trees")

    def test_fabric_requires(self):
        report = analyze_log("""[12:00:14] [main/INFO]: Loading Minecraft 1.20.4 with Fabric Loader 0.15.6
[12:00:15] [main/ERROR]: Incompatible mods found!
net.fabricmc.loader.impl.FormattedException: Some mods are incompatible
 - Mod 'Hats' (hats) 1.0 requires version 3 or later of mod 'Lib' (lib), which is missing!
""")
        self.assertEqual(report.title, "Mod dependency mismatch")
        self.assertIn("version 3", report.as_text())
        self.assertEqual(dict(report.facts)["Loader"], "Fabric 0.15.6")

    def test_forge_dependency_message_and_installed_version(self):
        report = analyze_log("""Failure message: Mod example requires api 5 or above
Currently, api is 4
Failure message: Mod second requires third
""")
        self.assertIn("api is 4", report.as_text())
        self.assertIn("second requires third", report.as_text())

    def test_mixin_and_missing_mod(self):
        for line, expected in [
            (
                "[12:00:15] [main/ERROR]: Mixin apply failed core.json:Test from mod test_id",
                "test_id",
            ),
            ("Failed to load mod: my-addon", "my-addon"),
        ]:
            with self.subTest(line=line):
                self.assertEqual(dict(analyze_log(line).facts)["Check first"], expected)

    def test_class_version(self):
        report = analyze_log(
            "java.lang.UnsupportedClassVersionError: source (class file version 65.0), runtime recognizes class file versions up to 61.0"
        )
        self.assertIn("Java 21", report.steps[0])

    def test_memory_and_duplicate_errors(self):
        heap = analyze_log("java.lang.OutOfMemoryError: Java heap space")
        native = analyze_log("java.lang.OutOfMemoryError: unable to create native thread")
        self.assertIn("maximum heap", heap.steps[0])
        self.assertNotIn("maximum heap", native.steps[0])
        self.assertEqual(analyze_log("Duplicate mods found!").title, "Duplicate mods")

    def test_runtime_mismatch_is_not_assumed_for_asm_bytecode_errors(self):
        result = analyze_log(
            "java.lang.IllegalArgumentException: Unsupported class file major version 65"
        )
        self.assertEqual(result.title, "Unsupported bytecode")
        self.assertIn("bytecode reader", result.steps[0])

    def test_core_frame_before_mod_frame(self):
        result = analyze_log("""java.lang.RuntimeException: Mod loading failed
-- MOD example --
Failure message: Failed to load
java.lang.NoSuchFieldError: foo
at TRANSFORMER/minecraft@1.20.1/net.minecraft.Draw.go(Draw.java:9)
at example.Pipe.load(Pipe.java:1) ~[pipes-1.1.jar:?]
""")
        self.assertEqual(result.title, "NoSuchFieldError")
        self.assertEqual(dict(result.facts)["Check first"], "pipes")
        self.assertIn("Draw.java:9", result.as_text())
        self.assertIn("Pipe.java:1", result.as_text())

    def test_memory_does_not_implicate_allocating_mod(self):
        result = analyze_log(
            "java.lang.OutOfMemoryError: Java heap space\nat example.X.run(X.java:2) ~[some-mod-1.jar:?]"
        )
        self.assertNotIn("Check first", dict(result.facts))

    def test_no_crash_from_info_warn_or_benign_text(self):
        text = """[10:01:10] [main/WARN]: java.lang.ClassNotFoundException: optional.Entry
[10:01:11] [main/INFO]: Failed to load mod: example
[10:02:00] [Render thread/INFO]: [CHAT] java.lang.OutOfMemoryError
Some text about a NullPointerException
"""
        self.assertEqual(analyze_log(text).title, NO_RESULT)
        self.assertEqual(analyze_log("Exit code: 1").search, "")
        with self.assertRaises(ValueError):
            analyze_log("  \n")

    def test_search_excludes_error_message_and_local_data(self):
        report = analyze_log(
            r"java.lang.NullPointerException: C:\Users\private\secret.txt --token ABC"
        )
        self.assertEqual(report.search, "minecraft NullPointerException")


class InputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ["logs", "crash-reports", "mods"]:
            (self.root / name).mkdir()
        self.log = self.root / "logs/latest.log"
        self.crash = self.root / "crash-reports/crash-test.txt"

    def test_newest_and_direct_input(self):
        self.log.write_text("java.lang.VerifyError")
        self.crash.write_text("java.lang.NullPointerException")
        os.utime(self.crash, (100, 100))
        self.assertEqual(newest_report(self.root), self.log)
        self.assertEqual(newest_report(self.crash.parent), self.crash)
        self.assertEqual(analyze_path(self.root).title, "VerifyError")
        os.utime(self.log, (100, 100))
        self.assertEqual(newest_report(self.root), self.crash)
        self.assertEqual(analyze_path(self.log).title, "VerifyError")

    def test_exact_class_lookup_never_blames_provider(self):
        for kind, name in [
            ("ClassNotFoundException", "a.b.Test$A"),
            ("NoClassDefFoundError", "a/b/Test$A"),
        ]:
            with self.subTest(kind=kind):
                self.log.write_text("java.lang." + kind + ": " + name)
                for stem, entry in [("exact", "a/b/Test$A.class"), ("other", "a/b/Test$AB.class")]:
                    with zipfile.ZipFile(self.root / f"mods/{stem}.jar", "w") as jar:
                        jar.writestr(entry, "")
                report = analyze_path(self.root)
                self.assertIn("exact.jar", report.as_text())
                self.assertNotIn("other.jar", report.as_text())
                self.assertNotIn("Check first", dict(report.facts))

    def test_folder_prefers_local_report_for_saved_crash(self):
        self.crash.write_text("java.lang.VerifyError")
        os.utime(self.crash, (100, 100))
        self.log.write_text(
            r"[main/FATAL]: Crash report saved to: #@!@# C:\instance\crash-reports\crash-test.txt"
        )
        self.assertEqual(newest_report(self.root), self.crash)
        self.assertEqual(dict(analyze_path(self.log).facts)["Source"], "latest.log")
        self.log.write_text("Crash report saved to: ../../crash-missing.txt")
        self.assertEqual(newest_report(self.root), self.log)
        self.log.write_text("[CHAT] Crash report saved to: crash-reports/crash-test.txt")
        self.assertEqual(newest_report(self.root), self.log)

    def test_failures_are_actionable(self):
        with self.assertRaisesRegex(ValueError, "latest.log"):
            newest_report(self.root)
        self.log.write_bytes(b"\x00\xff")
        with self.assertRaisesRegex(ValueError, "binary"):
            read_log(self.log)
        self.log.write_bytes(b"\xef\xbb\xbfjava.lang.VerifyError: \xff")
        self.assertEqual(analyze_path(self.log).title, "VerifyError")

    def test_large_logs_keep_head_and_tail(self):
        self.log.write_bytes(b"header\n" + b"middle\n" * 100 + b"java.lang.OutOfMemoryError\n")
        with patch("reports.MAX_BYTES", 100):
            text, truncated = read_log(self.log)
            self.assertTrue(truncated)
            self.assertTrue(text.startswith("header"))
            self.assertIn("OutOfMemoryError", text)
            self.assertIn("Large file", analyze_path(self.log).as_text())
