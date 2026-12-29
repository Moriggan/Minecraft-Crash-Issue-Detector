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

The checker covers common numeric Fabric predicates, Maven intervals and one level of explicitly bundled Fabric modules, with size limits. Unusual version schemes, loader bridges and embedded libraries may require manual review. Scans cannot establish runtime compatibility.

## Auto Fix

1. Close Minecraft and back up your worlds. Open **Auto Fix**. Choose a client instance or its `mods` folder and confirm the game release and loader. When a crash report identifies them, these fields are filled in for you.
2. Choose **Preview fixes**. With online matching enabled, this sends JAR SHA-512 hashes, project IDs, the Minecraft version and loader to [Modrinth](https://docs.modrinth.com/api/operations/versionsfromhashes/). The app never uploads JAR contents, file paths or logs. Uncheck Modrinth for an offline review of local conflicts and duplicates.
3. Review the files and reasons. Select only the changes you want. **Disable** and **Generate** start unchecked. Changing the list clears approval. Confirm that Minecraft is closed, then choose **Back up and apply**.
4. Test the result with a copy of your world. The app rescans the mods folder after you close the repair dialog.

### Keep both mods enabled

Leave **Find and generate compatibility patches** checked in Auto Fix. **Preview fixes** groups supported options by the names of the installed JARs, before any option to disable a mod. Choose one solution per conflict. If you update another member of the pair, preview again before applying the patch.

| Option | What the app checks | What changes |
| --- | --- | --- |
| **Match** | A loader declaration blocks a version range or a Modrinth incompatibility names the installed build. The target JAR must match a known project by hash. | Replaces the affected version with a stable release for the selected game and loader, checking known constraints and the downloaded mod's actual metadata. The replacement may be older. |
| **Bridge** | The current rule recognizes Fabric Sodium 0.5.x and Continuity with Fabric API. All three must have recognized hashes. | Adds [Indium](https://modrinth.com/mod/indium) only when a matching stable release explicitly requires the exact installed Sodium build. |
| **Generate** | Local recipe data shows a missing equivalent item tag or two simple recipes competing for one item. | Adds a separate, removable `mcd_compat_*.jar` with only data and loader metadata. Both original JARs stay untouched. |

**Match** and **Bridge** use Modrinth. **Generate** also works offline. The preview builds the data in memory. Auto Fix writes the selected patch only after approval and a verified JAR backup. You can undo it with **Restore backup**.

Local generation supports Minecraft 1.20, 1.20.1, 1.21 and 1.21.1 for Forge and Fabric, and 1.21 and 1.21.1 for NeoForge. Fabric needs Fabric API or its resource loader module. Each generated JAR targets the selected game version. Restore it before upgrading your instance or removing either source mod, then scan again.

- A tag fix links an undefined item tag, such as `#c:tin_ingots`, to a single equivalent source, such as `#forge:ingots/tin`. It supports conventional ingot, nugget, dust, plate and gem names. Existing target tags and ambiguous providers are skipped.
- A recipe fix adds stonecutter choices when two mods have different outputs for the same single item in simple crafting recipes. It keeps the original crafting recipes and output counts. Review the effect on game balance. Custom serializers, conditional recipes and overridden recipe paths are skipped.

The app reads top-level JAR data. World data packs, server rules, runtime scripts and mod settings can change how recipes behave. These suggestions cannot establish that a conflict caused a crash. Auto Fix never rewrites Java classes, removes loader conflict declarations or generates mixins. Some conflicts require a mod author to change code. Test with a copy of your world.

### Other changes

- **Install** adds missing required projects from Modrinth dependency links or a small set of known library IDs. The planner follows required projects of new releases and respects explicit version pins. It skips optional dependencies.
- **Update** replaces a hash-identified mod when its game version, loader or a supported dependency requirement is incompatible. It looks for a [listed stable release](https://docs.modrinth.com/api/operations/getprojectversions/) for the selected game and loader. Matching builds can be older than your current version. The app never replaces an unmatched file by filename alone.
- **Disable** changes a conflicting file's extension to `.jar.disabled`. Evidence comes from duplicate IDs, Fabric `breaks`, NeoForge incompatibilities or Modrinth declarations. A stack trace alone never triggers disabling. Ambiguous duplicates and protected dependencies can require manual action.

Availability depends on project metadata. CurseForge-only releases, unrecognized JARs and some complex conflicts may have no automatic fix. No API key is required.

### Backups and restore

Each approved repair first copies **all active top-level mod JARs** into `crash-detector-backups/<timestamp>/originals` beside the mods folder and verifies the copies. Keep enough disk space for a full copy and the selected downloads. Saves, configurations and other instance files are outside this backup.

The app stages downloads from Modrinth's HTTPS CDN, verifies file sizes and SHA-512 digests, and checks mod metadata before applying changes. It stops if the active files changed since preview. A failed file swap triggers rollback. A checksum verifies the downloaded bytes against the listing and cannot establish that third-party code is safe. Only approve mods you trust.

To undo a repair, close Minecraft, select **Restore backup**, open the dated folder's `manifest.json`, review the affected files and confirm. Restore reverses the listed changes and preserves unrelated files. If a changed file has since been edited, automatic restore stops. Keep the backup folder in its original location. An interrupted transaction can also be recovered from its manifest.

**Search GitHub** lets you edit and confirm a proposed issue search before the app opens your browser. Ordinary log and mod scans are offline.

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
