"""Run with a source directory as the only argument. No real mods or network."""
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

root = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(root), str(root / "tests")]
from test_compatibility import tag_pair
from test_repairs import Catalog, fabric
from repair_plan import make_plan
from repairs import apply_plan, restore_backup, read_restore


def files(path):
    return {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}


def check(condition, label):
    if not condition:
        raise AssertionError(label)


def exercise(game, loader, mixed=False):
    with tempfile.TemporaryDirectory() as tmp:
        instance = Path(tmp)
        mods = instance / "mods"
        mods.mkdir()
        tag_pair(mods, loader, game.startswith("1.21"))
        if loader == "fabric":
            (mods / "api.jar").write_bytes(fabric("fabric-api"))
        catalog = None
        expected = ["Generate"]
        if mixed:
            catalog = Catalog()
            old = fabric("app", "1")
            (mods / "app.jar").write_bytes(old)
            catalog.add("App", "1", "app.jar", old, game="1.19.2")
            catalog.add("App", "2", "app.jar", fabric("app", "2", depends={"lib": ">=2"}),
                        links=[("required", "Lib", None)])
            catalog.add("Lib", "2", "lib.jar", fabric("lib", "2"))
            (mods / "conflict.jar").write_bytes(fabric("conflict", breaks={"legacy": "*"}))
            (mods / "legacy.jar").write_bytes(fabric("legacy"))
            expected += ["Update", "Install", "Disable"]
        (mods / "disabled.jar.disabled").write_bytes(b"keep")
        (mods / "config.txt").write_bytes(b"keep too")
        initial = files(mods)
        active = {n: b for n, b in initial.items() if n.endswith(".jar")}
        plan = make_plan(mods, game, loader, catalog)
        check(sorted(c.kind for c in plan.changes) == sorted(expected), "unexpected preview")
        check(files(mods) == initial, "preview modified files")
        backup = apply_plan(plan, plan.changes, confirmed=True, client=catalog)
        check(files(backup / "originals") == active, "full active backup mismatch")
        manifest = read_restore(backup)
        check(manifest.state == "applied", "state after apply")
        for name, value in manifest.after.items():
            check(hashlib.sha512((mods / name).read_bytes()).hexdigest() == value, "wrong target")
        if mixed:
            check((mods / "legacy.jar.disabled").read_bytes() == initial["legacy.jar"], "disable")
            check(not (mods / "legacy.jar").exists(), "still enabled")
            check((mods / "app.jar").read_bytes() != initial["app.jar"], "update")
        patch = next(c for c in plan.changes if c.kind == "Generate")
        with ZipFile(mods / patch.target) as jar:
            check(jar.testzip() is None, "CRC")
            check(not any(n.endswith(".class") for n in jar.namelist()), "found class file")
        (mods / "later.jar").write_bytes(fabric("later"))
        initial["later.jar"] = (mods / "later.jar").read_bytes()
        restore_backup(manifest, confirmed=True)
        check(files(mods) == initial, "byte mismatch after restore")
        check(json.loads((backup / "manifest.json").read_text("utf-8"))["state"] == "restored",
              "state after restore")
        print("PASS", game, loader, "+".join(expected), len(active), "active JARs verified")


for game in ("1.20", "1.20.1", "1.21", "1.21.1"):
    for loader in ("forge", "fabric", "neoforge"):
        if loader != "neoforge" or game.startswith("1.21"):
            exercise(game, loader)
exercise("1.20.1", "fabric", True)
