"""Local file selection and plain-text results shared by the UI and tests."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from mod_scan import Inventory
from repair_plan import LOADERS, violations

MAX_BYTES = 8 * 1024 * 1024


@dataclass
class Report:
    title: str
    explanation: str
    facts: list[tuple[str, str]] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    search: str = ""
    inventory: list[str] = field(default_factory=list)
    mods_folder: Path | None = None  # Local shortcut, never included in the shared report.

    def as_text(self) -> str:
        lines = [self.title, self.explanation, ""]
        lines.extend(f"{key}: {value}" for key, value in self.facts)
        if self.steps:
            lines.extend(["", "Next steps"])
            lines.extend(f"{i}. {step}" for i, step in enumerate(self.steps, 1))
        if self.evidence:
            lines.extend(["", "Evidence", *self.evidence])
        if self.inventory:
            lines.extend(["", "Scanned files", *self.inventory])
        return "\n".join(lines).strip()


def newest_report(folder: Path) -> Path:
    """Select by modification time, preferring a crash report on ties."""
    reports = folder if folder.name.lower() == "crash-reports" else folder / "crash-reports"
    logs = folder if folder.name.lower() == "logs" else folder / "logs"
    candidates = [p for p in reports.glob("*.txt") if p.is_file()]
    latest = logs / "latest.log"
    if latest.is_file():
        candidates.append(latest)
    if not candidates:
        raise ValueError("No crash-reports/*.txt or logs/latest.log found. Open a report directly.")
    chosen = max(candidates, key=lambda p: (p.stat().st_mtime_ns, p != latest, p.name))
    if chosen == latest and len(candidates) > 1:
        # The "saved to" line can make latest.log newer than the actual crash.
        # Match against local candidates only. Never open a path taken from a log.
        with latest.open("rb") as stream:
            stream.seek(max(0, latest.stat().st_size - 65536))
            tail = stream.read(65536).decode("utf-8", errors="replace")
        for line in reversed(tail.splitlines()):
            match = re.search(
                r"crash report saved to:.*?[\s/\\](crash-[\w.-]+\.txt)\s*$", line, re.IGNORECASE
            )
            if match and "[CHAT]" not in line:
                return next((p for p in candidates if p.name == match[1]), latest)
    return chosen


def read_log(path: Path) -> tuple[str, bool]:
    if path.suffix.lower() not in {".txt", ".log"} or not path.is_file():
        raise ValueError("Choose an existing .txt crash report or .log file.")
    with path.open("rb") as src:
        data = src.read(MAX_BYTES + 1)
        truncated = len(data) > MAX_BYTES
        if truncated:
            # Retain the exception at the top of a report and the end of a session log.
            half = MAX_BYTES // 2
            src.seek(-half, 2)
            head, tail = data[:half], src.read(half)
            data = head.rsplit(b"\n", 1)[0] + b"\n" + tail.split(b"\n", 1)[-1]
    if b"\x00" in data:
        raise ValueError("This looks like a binary file. Open a plain-text Minecraft log.")
    return data.decode("utf-8-sig", errors="replace"), truncated


def inventory_report(scan: Inventory) -> Report:
    duplicates, missing = scan.duplicates, scan.missing
    problems = set()
    for loader in LOADERS:
        mods = {
            name: meta
            for name, entries in scan.descriptors.items()
            for meta in entries
            if meta.loader == loader
        }
        problems.update(violations(mods, "").values())
    issues = len(duplicates) + len(missing) + len(scan.warnings) + len(problems)
    title = (
        f"{issues} item{'s' if issues != 1 else ''} to review"
        if issues
        else "No obvious issues found"
    )
    report = Report(
        title,
        "Checks top-level client mods, common version ranges and declared conflicts. Bundled libraries may supply missing IDs. Use Auto Fix to preview compatible changes.",
        [
            ("JAR files", str(len(scan.files))),
            ("Mod IDs", str(len(scan.owners))),
            ("Duplicate IDs", str(len(duplicates))),
            ("Unverified dependencies", str(len(missing))),
            ("Version or mod conflicts", str(len(problems))),
            ("Read warnings", str(len(scan.warnings))),
        ],
        inventory=scan.files,
    )
    if problems:
        report.evidence.extend(sorted(problems))
        report.steps.append(
            "Review incompatible versions and hard conflicts in Auto Fix, then confirm only the changes you want."
        )
    if duplicates:
        report.steps.append(
            "In a copy of the instance, keep one compatible version of each duplicate ID and retest."
        )
        for key, files in sorted(duplicates.items()):
            report.evidence.append(f"Duplicate {key} — {', '.join(files)}")
    if missing:
        report.steps.append(
            "Check whether each dependency is bundled before adding it. Match the mod loader and Minecraft version."
        )
        for owner, dep in missing:
            report.evidence.append(f"{owner} requires {dep} — ID not found in top-level mods")
    if scan.warnings:
        report.steps.append(
            "Check unreadable files against the original downloads. Some libraries have no mod descriptor."
        )
        report.evidence.extend(scan.warnings)
    return report
