# Minecraft Crash Issue Detector

A desktop helper for Minecraft Java Edition. Open a crash report, paste a log, or choose an instance folder to see what failed, the evidence for a likely suspect, and what to try next. The app reads files locally. It never moves mods, changes settings, or edits worlds during a scan.

## Diagnose a crash

1. In **Crash analysis**, drop a `.txt` or `.log` file onto the window. You can also use **Open report**, **Paste log**, or **Choose folder**.
2. Start with **Check first** when it appears. Compare the exception, stack frame, affected block and coordinates with the listed suspects. The mod where an error surfaced may depend on another mod that triggered it.
3. Use **Check mods** if the report belongs to an instance with a nearby `mods` folder. You can also open **Mod checker** independently.
4. Back up the world and test one change at a time in a copy of the instance. **Copy report** and **Save as** export a plain-text summary. Check error messages, filenames and coordinates for personal details before sharing.

Folder scans select the newest `crash-reports/*.txt` or `logs/latest.log` by modification time. If the newer log names a saved crash report in that instance, the app reads that report. Open a file directly to override this selection. When a file exceeds 8 MiB, only the first and last 4 MiB are analyzed.

Use **Ctrl+O** to open a file or mods folder, **Ctrl+V** to analyze clipboard text on the crash tab, and **Ctrl+S** to save a report. A file or instance path can also be passed as the first argument when starting the app.

## What it checks

- Java exceptions and nested causes, loader dependency messages, duplicate mods, mixin failures, memory problems, unsupported class versions and graphics initialization errors.
- The first relevant mod frame, explicit loader IDs, JAR names, Forge suspect lists, block namespaces and coordinates when available.
- Exact missing-class paths in top-level mod JARs when reading a log inside an instance. Finding a class identifies a possible provider. The class may still fail to load.
- Duplicate IDs, unreadable JARs and potentially missing required dependencies from [Fabric](https://wiki.fabricmc.net/documentation:fabric_mod_json_spec), [Forge](https://docs.minecraftforge.net/en/1.20.1/gettingstarted/modfiles/) and [NeoForge](https://docs.neoforged.net/docs/gettingstarted/modfiles/) metadata. JARs are read as ZIP archives. Their code is never executed.

The mod checker targets client instances. It does not resolve nested JARs, evaluate version ranges or prove that mods can run together. A bundled library can satisfy a dependency that appears missing. Confirm the loader's message before installing anything.

**Search GitHub** lets you edit and confirm the proposed issue search before opening a browser. Scans do not upload logs or call external APIs. No account or token is needed.

## Run from source

Use Python 3.8 or newer. Development and Windows builds have been tested with Python 3.12. Set up a virtual environment in the repository folder.

```sh
python -m venv .venv
```

Activate with `.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS or Linux. Then run

```sh
python -m pip install -r requirements.txt
python crash_analyzer.py
```

## Test and build

```sh
python -m unittest discover -s tests -v
python -m pip install "pyinstaller>=6.6,<7"
python -m PyInstaller crash_analyzer.spec
```

Build on Windows to produce `dist/crash_analyzer.exe` using the included icon. The tests use synthetic reports and temporary JARs. GUI tests use Qt's offscreen platform.

## License

[MIT](LICENSE). Minecraft is a trademark of Mojang AB. This independent project is unaffiliated with Mojang or Microsoft.
