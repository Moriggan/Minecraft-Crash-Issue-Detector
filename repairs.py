"""Confirmed repairs with a verified snapshot and a reversible file transaction."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QLockFile

from modrinth import SHA512, Modrinth, digest, jar_name
from repair_plan import (
    Change,
    Plan,
    check_selection,
    regular,
    snapshot,
    validate_staged,
)

BACKUPS = "crash-detector-backups"
MANIFEST = "manifest.json"


@dataclass(frozen=True)
class Restore:
    backup: Path
    folder: Path
    before: dict[str, str]
    after: dict[str, str]
    state: str


@contextmanager
def _lock(folder: Path):
    regular(folder, directory=True)
    root = folder.parent / BACKUPS
    root.mkdir(exist_ok=True)
    regular(root, directory=True)
    lock = QLockFile(str(root / ".repair.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("A repair is already in progress or the backup folder is not writable.")
    try:
        yield root
    finally:
        lock.unlock()


def _copy(source: Path, dest: Path, expected: str):
    regular(source)
    with source.open("rb") as src, dest.open("xb") as out:
        shutil.copyfileobj(src, out, length=1024 * 1024)
        out.flush()
        os.fsync(out.fileno())
    if digest(dest) != expected:
        raise ValueError(f"Copy verification failed for {source.name}.")


def _record(session: Restore, state: str):
    data = {
        "format": 1,
        "folder": str(session.folder),
        "state": state,
        "before": session.before,
        "after": session.after,
    }
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=session.backup, delete=False
    ) as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, session.backup / MANIFEST)


def read_restore(backup: Path) -> Restore:
    backup = backup.absolute()
    if backup.parent.name != BACKUPS:
        raise ValueError(f"Select a dated backup inside {BACKUPS}.")
    for directory in (backup.parent, backup, backup / "originals"):
        regular(directory, directory=True)
    manifest = backup / MANIFEST
    if regular(manifest).st_size > 4 * 1024 * 1024:
        raise ValueError("Unexpected backup manifest size.")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("Unrecognized backup.")
    if data.get("state") not in ("applied", "applying", "restoring"):
        raise ValueError("This backup has no pending changes to restore.")
    folder = Path(data.get("folder", ""))
    if (
        not folder.is_absolute()
        or folder.parent != backup.parent.parent
        or folder.name in ("..", BACKUPS)
    ):
        raise ValueError("The backup does not belong to this instance.")
    regular(folder, directory=True)
    for key in ("before", "after"):
        entries = data.get(key)
        if not isinstance(entries, dict) or len(entries) != len({n.casefold() for n in entries}):
            raise ValueError("Invalid file list in backup.")
        for name, value in entries.items():
            jar_name(name, disabled=key == "after")
            if not isinstance(value, str) or not SHA512.fullmatch(value):
                raise ValueError("Invalid file checksum in backup.")
    if not data["after"]:
        raise ValueError("Empty backup.")
    return Restore(backup, folder, data["before"], data["after"], data["state"])


def _check_unchanged(plan):
    current, _ = snapshot(plan.folder)
    if current != plan.snapshot:
        raise ValueError("The mods folder changed after preview. Run Auto Fix again.")


def _move(source: Path, target: Path):
    # Never overwrite a file that appeared while a download was in progress.
    if os.name == "nt":
        os.rename(source, target)  # On Windows this fails if target exists.
    else:
        os.link(source, target)
        try:
            source.unlink()
        except OSError as error:
            # The caller records only completed moves. Undo this partial move here.
            try:
                if not source.samefile(target):
                    raise ValueError("Destination changed during move.")
                target.unlink()
            except (OSError, ValueError) as cleanup:
                raise RuntimeError(
                    f"Partial move needs attention. Keep {source} and {target}. {cleanup}"
                ) from error
            raise


def _switch(folder, work, current, desired):
    """Park originals, publish verified files, and reverse completed moves on failure."""
    parked = work / "parked"
    parked.mkdir()
    moves = []
    try:
        for name, expected in current.items():
            source = folder / name
            regular(source)
            if digest(source) != expected:
                raise ValueError(f"{name} changed during repair.")
            _move(source, parked / name)
            moves.append((source, parked / name, expected))
        for name, expected in desired.items():
            source = work / "staged" / name
            _move(source, folder / name)
            moves.append((source, folder / name, expected))
        for name, expected in desired.items():
            if digest(folder / name) != expected:
                raise ValueError(f"Final verification failed for {name}.")
    except Exception as error:
        failed = []
        for original, moved, expected in reversed(moves):
            try:
                regular(moved)
                if digest(moved) != expected:
                    raise ValueError("File changed during rollback.")
                _move(moved, original)
            except (OSError, ValueError, RuntimeError):
                failed.append(moved.name)
        if failed:
            raise RuntimeError(
                f"Rollback needs attention for {', '.join(failed)}. Keep {work.parent}."
            ) from error
        if isinstance(error, RuntimeError):
            # An incomplete move still needs recovery even if earlier moves rolled back.
            raise
        raise ValueError(f"Changes rolled back. {error}") from error


def apply_plan(
    plan: Plan, selected: list[Change], *, confirmed: bool, client=None, progress=lambda _: None
) -> Path:
    if confirmed is not True:
        raise ValueError("Confirm the reviewed changes before applying.")
    check_selection(plan, selected)
    with _lock(plan.folder) as root:
        progress("Verifying the preview and available disk space…")
        _check_unchanged(plan)
        before = {c.old: plan.snapshot[c.old] for c in selected if c.old}
        after = {c.target: c.payload.sha512 if c.payload else before[c.old] for c in selected}
        extra = sum(
            c.payload.size if c.payload else (plan.folder / c.old).stat().st_size for c in selected
        )
        if shutil.disk_usage(root).free < plan.size + extra + 1024 * 1024:
            raise ValueError(
                "Not enough free space for a complete JAR backup and all staged files."
            )
        prefix = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_")
        backup = Path(tempfile.mkdtemp(dir=root, prefix=prefix)).absolute()
        originals = backup / "originals"
        originals.mkdir()
        session = Restore(backup, plan.folder, before, after, "preparing")
        _record(session, "preparing")
        for index, (name, expected) in enumerate(plan.snapshot.items(), 1):
            progress(f"Backing up and verifying {index} of {len(plan.snapshot)}  ·  {name}")
            _copy(plan.folder / name, originals / name, expected)
        _record(session, "backed-up")
        work = Path(tempfile.mkdtemp(dir=backup, prefix="transaction-"))
        stage = work / "staged"
        stage.mkdir()
        try:
            for change in selected:
                if change.compatibility and change.compatibility.generated:
                    progress(f"Generating {change.target}…")
                    with (stage / change.target).open("xb") as stream:
                        stream.write(change.compatibility.generated.content)
                elif change.package:
                    client = client or Modrinth()
                    progress(f"Downloading and verifying {change.target}…")
                    client.download(change.package, stage / change.target)
                else:
                    _copy(originals / change.old, stage / change.target, after[change.target])
            progress("Checking staged mod IDs, dependencies and target files…")
            validate_staged(plan, selected, stage)
            # Staging can take minutes. Recheck the full backup before touching live JARs.
            if snapshot(originals)[0] != plan.snapshot:
                raise ValueError("Backup verification failed after staging. No mods changed.")
            _check_unchanged(plan)
            check_selection(plan, selected)
            _record(session, "applying")
            progress("Applying the approved changes…")
            _switch(plan.folder, work, before, after)
        except RuntimeError:
            # Leave the transaction available for manual recovery if rollback failed.
            raise
        except Exception:
            _record(session, "cancelled")
            shutil.rmtree(work, ignore_errors=True)
            raise
        _record(session, "applied")
        shutil.rmtree(work, ignore_errors=True)
        return backup


def restore_backup(preview: Restore, *, confirmed: bool, progress=lambda _: None) -> Path:
    if confirmed is not True:
        raise ValueError("Confirm the restore first.")
    with _lock(preview.folder):
        if read_restore(preview.backup) != preview:
            raise ValueError("Backup changed since preview. Reopen it.")
        progress("Verifying backup and checking for later edits…")
        current = {}
        for name in preview.before.keys() | preview.after.keys():
            path = preview.folder / name
            actual = None
            if os.path.lexists(path):
                regular(path)
                actual = digest(path)
                current[name] = actual
            allowed = {preview.after.get(name)}
            if preview.state != "applied":  # A previous process stopped mid-transaction.
                allowed.update({None, preview.before.get(name)})
            if actual not in allowed:
                raise ValueError(
                    f"{name} changed after repair. Restore stopped to protect your edits."
                )
        work = Path(tempfile.mkdtemp(dir=preview.backup, prefix="restore-"))
        stage = work / "staged"
        stage.mkdir()
        try:
            for name, expected in preview.before.items():
                _copy(preview.backup / "originals" / name, stage / name, expected)
            _record(preview, "restoring")
            progress("Restoring original mod files…")
            _switch(preview.folder, work, current, preview.before)
        except RuntimeError:
            raise
        except Exception:
            _record(preview, preview.state)
            shutil.rmtree(work, ignore_errors=True)
            raise
        _record(preview, "restored")
        shutil.rmtree(work, ignore_errors=True)
        return preview.folder
