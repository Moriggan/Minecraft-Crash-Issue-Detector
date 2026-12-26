"""Offline analysis of crash reports and launcher logs. No Qt or network access."""

from __future__ import annotations

import os
import re
from pathlib import Path

from mod_scan import BUILTINS, class_providers
from reports import Report, newest_report, read_log

PREFIX = re.compile(r"^(?:\[[^\]]{1,160}\]\s*)+:?\s*")
EXCEPTION = re.compile(
    r'^(?:Caused by:\s*|Exception in thread "[^"]+"\s*)?'
    r"(?:[\w$]+\.)*([\w$]+(?:Exception|Error)|Exception|Error)(?=[:\s]|$)"
)
FRAME = re.compile(r"^at\s+(\S+)\(([^)]*)\)")
JAR = re.compile(r"\[([^][\r\n]+?\.jar)(?=[%!:~\]])", re.IGNORECASE)
SUSPECT = re.compile(r"^(?:Suspected Mod:\s*)?(.{1,100}?) \(([\w.-]+)\), Version: (\S+)")
BLOCK = re.compile(r"^Block: (?:Block\{)?([\w.-]+:[\w./-]+)")
COORDS = re.compile(r"^Block location: (?:World: )?\((-?\d+),\s*(-?\d+),\s*(-?\d+)\)")
LOADER = re.compile(
    r"^(NeoForge|Forge|Fabric Loader|fabricloader):\s*(?:[\w.]+:|Fabric Loader )?([\w.+-]+)",
    re.IGNORECASE,
)
REQUIRES = re.compile(
    r"^(?:Failure message:\s*|-\s*)?Mod\s+.+?\s+(?:requires|depends on|is incompatible with)\s+",
    re.IGNORECASE,
)
MOD_FAILURE = re.compile(
    r"(?:Failed to load mod:|ModID:|entrypoint stage .+?provided by)\s*['\"]?([\w.-]+)",
    re.IGNORECASE,
)
CORE = BUILTINS | {
    "client",
    "server",
    "mixin",
    "sponge-mixin",
    "modlauncher",
    "fmlcore",
    "javafmllanguage",
}
NO_RESULT = "No clear crash signature"


def _clean(line: str) -> str:
    line = line.strip()[:4096]
    # Optional mixin targets and chat messages often contain exception names.
    if "[CHAT]" in line[:200] or (
        re.search(r"/(?:WARN|INFO|DEBUG|TRACE)\]", line[:160], re.IGNORECASE)
        and "Loading Minecraft " not in line
    ):
        return ""
    return PREFIX.sub("", line, count=1)


def _context(lines: list[str]):
    facts = {}
    suspects = {}
    jars = {}
    for line in lines:
        if line.startswith(("Minecraft Version: ", "Java Version: ")):
            key, _, version = line.partition(" Version: ")
            facts[key] = version.split(",")[0][:64]
        elif match := LOADER.match(line):
            loader, version = match.groups()
            facts["Loader"] = (
                ("Fabric" if loader.lower().startswith("fabric") else loader) + " " + version
            )
        elif match := BLOCK.match(line):
            facts["Block"] = match[1]
        elif match := COORDS.match(line):
            facts["Position"] = ", ".join(match.groups())
        elif match := SUSPECT.match(line):
            display, mod_id, version = match.groups()
            suspects[mod_id.lower()] = f"{display} {version}"
        elif ".jar" in line and "|" in line:
            fields = [part.strip() for part in line.split("|", 4)]
            if len(fields) >= 4 and re.fullmatch(r"[\w.-]+", fields[2]):
                jars[fields[0].lower()] = fields[2].lower()
        elif line.startswith("Loading Minecraft ") and " with " in line:
            match = re.match(r"Loading Minecraft (\S+) with (.*?) Loader (\S+)", line)
            if match:
                facts.update(Minecraft=match[1], Loader=f"{match[2]} {match[3]}")
    return facts, suspects, jars


def _frame_owner(line, suspects, jars):
    """Prefer loader IDs and mod-list entries over inferred JAR stems."""
    frame = FRAME.match(line)
    if not frame:
        return "", ""
    method, source = frame.groups()
    label = f"{'.'.join(method.split('/')[-1].split('.')[-2:])} ({source})"
    module = re.search(r"(?:^|/)([\w.-]+)@[^/]+/", method)
    if module:
        return module[1].lower(), label
    jar = JAR.search(line)
    if jar and jar[1].lower() in jars:
        return jars[jar[1].lower()], label
    for part in method.lower().split("."):
        if part in suspects:
            return part, label
    if jar:
        stem = jar[1][:-4].lower()
        return re.split(r"[-_](?=v?\d)", stem, maxsplit=1)[0], label
    return "", label


def _dependencies(lines: list[str]) -> list[str]:
    matches = []
    for index, line in enumerate(lines):
        if REQUIRES.match(line) or ("Mod ID:" in line and "Requested by:" in line):
            matches.append(line.partition("Failure message: ")[2] or line)
            if index + 1 < len(lines) and lines[index + 1].startswith("Currently,"):
                matches.append(lines[index + 1])
    return list(dict.fromkeys(item[:380] for item in matches))


def _advice(kind: str, cause: str, mod: str, block: str) -> list[str]:
    if kind == "Unsupported bytecode":
        return [
            "Check the loader and mod builds. An older bytecode reader can reject a class even when Java itself is current.",
            "Match the failing mod to your pack’s Minecraft and Java versions before retesting.",
        ]
    if kind == "UnsupportedClassVersionError":
        versions = re.findall(r"(?:class file version|major version) (\d{2,3})", cause)
        if versions and 49 <= int(versions[0]) <= 100:
            needed = int(versions[0]) - 44
            return [
                f"The class needs Java {needed} or newer. Check the Java executable selected for this launcher profile.",
                f"If the pack cannot run on Java {needed}, use a mod build compiled for the pack’s Java version.",
            ]
        return [
            "Check the Java version in the launcher profile against the requirements of the game, loader and mods."
        ]
    if kind == "OutOfMemoryError":
        if "heap space" in cause.lower() or "GC overhead" in cause:
            return [
                "Check the launcher’s maximum heap setting. Increase it gradually only if the system has memory to spare.",
                "Lower render distance and test without high-resolution resource packs. Check whether memory rises over time.",
            ]
        return [
            "Check the full memory error and available system memory. Native, thread and heap limits need different fixes."
        ]
    if kind in {"NoClassDefFoundError", "ClassNotFoundException"}:
        return [
            "Check the named class against the mod’s required libraries and loader. A library may be missing, incompatible or unable to initialize.",
            "Verify client and server builds, then retest with matching versions in a copy of the instance.",
        ]
    if kind in {
        "NoSuchMethodError",
        "NoSuchFieldError",
        "AbstractMethodError",
        "VerifyError",
        "IncompatibleClassChangeError",
    }:
        return [
            "Check that the calling mod and its libraries target the same Minecraft and loader version.",
            "Check for old copies of updated mods and restore the last working set together.",
        ]
    if kind == "Duplicate mods":
        return [
            "Run the mod checker. In a copy of the instance, keep one compatible JAR for each duplicate ID."
        ]
    if kind == "Mixin failure" or "Mixin" in kind or "Injection" in kind:
        return [
            "Check the mod named by the failing mixin and other mods changing the same class.",
            "Verify the loader and mod builds. Test recent changes one at a time in a copy of the instance.",
        ]
    if kind == "Graphics initialization":
        return [
            "Check the GPU used by the launcher and its OpenGL driver. Test without shaders or custom rendering mods in a copy."
        ]
    if kind == "StackOverflowError":
        return [
            "Look for repeating frames in the stack. Test the mods responsible for those calls in a copy of the instance."
        ]
    if block:
        return [
            f"Back up your world. In a copy, check for a compatible update to {mod or 'the block’s mod'} and its required libraries.",
            f"Revisit the same area to test {block}. If rendering triggers the crash, try without shaders or rendering add-ons, one change at a time.",
        ]
    if mod:
        return [
            f"Check {mod} and its required libraries against your Minecraft and loader versions.",
            "Back up saves before testing changes. Revert recent updates one at a time in a copy of the instance.",
        ]
    return [
        "Open the full crash report for this session. Check the first mod frame below the deepest “Caused by” line.",
        "Back up saves and test recent mod changes one at a time in a copy of the instance.",
    ]


def _failure(lines: list[str]):
    """Keep the causal chain separate from stack dumps in later report sections."""
    errors = []
    special = []
    for index, line in enumerate(lines):
        if (
            line.startswith("-- ")
            and errors
            and errors[-1][1] not in {"Exception", "RuntimeException", "ModLoadingException"}
        ):
            break
        match = EXCEPTION.match(line)
        if match and match[1] != "Error":
            errors.append((index, match[1]))
        if "Unsupported class file major version" in line:
            special.append((index, "Unsupported bytecode"))
        elif "Mixin apply failed" in line or "Mixin transformation of " in line:
            special.append((index, "Mixin failure"))
        elif "DuplicateModsFoundException" in line or "Duplicate mods found" in line:
            special.append((index, "Duplicate mods"))
        elif "GLFW error 65542" in line or "Pixel format not accelerated" in line:
            special.append((index, "Graphics initialization"))
        elif MOD_FAILURE.search(line) or line.startswith("Failure message:"):
            special.append((index, "Mod loading failure"))
    if special and (
        not errors
        or errors[-1][1]
        in {
            "Exception",
            "RuntimeException",
            "FormattedException",
            "DuplicateModsFoundException",
            "IllegalStateException",
            "IllegalArgumentException",
            "ModLoadingException",
        }
    ):
        return special[-1]
    if errors:
        return errors[-1]
    return None


def analyze_log(text: str, mods_folder: Path | None = None) -> Report:
    if not text.strip():
        raise ValueError("The log is empty. Choose a report from the failed launch.")
    # A log may include the entire crash report after unrelated startup errors.
    text = text.rsplit("---- Minecraft Crash Report ----", 1)[-1]
    lines = [clean for raw in text.splitlines() if (clean := _clean(raw))]
    facts, suspects, jars = _context(lines)
    requirements = _dependencies(lines)
    if requirements:
        return Report(
            "Mod dependency mismatch",
            "The loader lists requirements that this instance did not satisfy.",
            list(facts.items()),
            [
                "Check the required and installed versions below. Match the dependency to both Minecraft and the loader.",
                "Use the mod checker to look for duplicate IDs or absent libraries before changing files.",
            ],
            requirements,
            "minecraft mod dependencies",
        )
    failure = _failure(lines)
    if not failure:
        return Report(
            NO_RESULT,
            "This input does not identify a specific failure.",
            list(facts.items()),
            [
                "Open the crash report from the failed launch, or scan logs/latest.log immediately after the crash.",
                "If the game stopped before writing either file, check the launcher's output and Java crash logs.",
            ],
        )

    index, kind = failure
    cause = lines[index]
    explicit = MOD_FAILURE.search(cause)
    mixin = re.search(r"\bfrom mod ([\w.-]+)", cause)
    owner = (explicit or mixin)[1].lower() if explicit or mixin else ""
    evidence = []
    frame_label = ""
    mod_frame = ""
    module = ""
    for line in lines[index + 1 : index + 20]:
        if line.startswith(("-- ", "Caused by:", "Suppressed:", "Stacktrace:")):
            break
        if FRAME.match(line):
            module, label = _frame_owner(line, suspects, jars)
            if not frame_label:
                frame_label = label
            if module and module not in CORE and not module.startswith(("java.", "jdk.")):
                mod_frame = label
                owner = owner or module
                break
    block = facts.get("Block", "")
    namespace = block.partition(":")[0]
    if not owner and namespace and namespace not in CORE:
        owner = namespace
    if not owner and len(suspects) == 1:
        owner = next(iter(suspects))
    if (
        kind in {"OutOfMemoryError", "Graphics initialization", "Duplicate mods"}
        or owner in CORE
        or not re.fullmatch(r"[\w.-]{1,100}", owner)
    ):
        owner = ""

    if owner:
        facts = {"Check first": suspects.get(owner, owner), **facts}
    if frame_label:
        evidence.append(f"First frame  ·  {frame_label}")
    if mod_frame and mod_frame != frame_label:
        evidence.append(f"First mod frame  ·  {mod_frame}")
    corroborated = bool(mod_frame) and namespace == owner == module
    if corroborated:
        evidence.append(f"The block namespace also matches {owner}.")
    others = [label for mod_id, label in suspects.items() if mod_id != owner]
    if others:
        evidence.append("Also listed by the report  ·  " + ", ".join(others))
    if kind in {"NoClassDefFoundError", "ClassNotFoundException"}:
        missing = re.search(r"Found(?:Exception|Error):\s+([\w$./]+(?:[./][\w$]+)+)", cause)
        if missing:
            name = missing[1].replace("/", ".")
            facts["Class"] = name
            try:
                if mods_folder and mods_folder.is_dir():
                    providers = class_providers(mods_folder, name)
                    if providers:
                        evidence.append("Class present in  ·  " + ", ".join(providers))
                    else:
                        evidence.append("Class not found in readable top-level mod JARs.")
            except OSError:
                evidence.append("The mods folder could not be checked.")

    # Only generated terms are proposed for a manually confirmed issue search.
    version = facts.get("Minecraft", "")
    if not re.fullmatch(r"[\d.]{1,20}", version):
        version = ""
    query = " ".join(filter(None, ["minecraft", owner, kind, version]))
    title = kind
    description = "The exception alone does not identify a responsible mod."
    if owner:
        description = "Start with the mod indicated by the report. A dependency or another mod can also trigger this failure."
    if corroborated:
        description = f"The first mod frame and the block ID both point to {owner}. Check this mod and its dependencies first."
    if kind in {"UnsupportedClassVersionError", "OutOfMemoryError", "Graphics initialization"}:
        description = "Check the runtime and launcher settings for this instance."
    if (
        block
        and "render" in frame_label.lower()
        and kind not in {"OutOfMemoryError", "UnsupportedClassVersionError"}
    ):
        title = "Block rendering failed"
        facts["Exception"] = kind
    evidence.append(cause[:480])
    return Report(
        title, description, list(facts.items()), _advice(kind, cause, owner, block), evidence, query
    )


def analyze_path(path: Path) -> Report:
    if path.is_dir():
        path = newest_report(path)
    text, truncated = read_log(path)
    mods = (
        path.parent.parent / "mods"
        if path.parent.name.lower() in {"logs", "crash-reports"}
        else None
    )
    result = analyze_log(text, mods)
    if mods and os.path.isdir(mods):
        result.mods_folder = mods
    result.facts.append(("Source", path.name))
    if truncated:
        result.evidence.insert(0, "Large file — analyzed only the first and last 4 MiB.")
    return result
