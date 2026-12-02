"""Database backups: a consistent gzipped snapshot, the retention policy, free disk. Standard library only.

Used by scripts/backup_db.py (nightly), the 'Download backup' buttons and /api/health. Nothing here leaves the machine.
"""
import glob
import gzip
import os
import re
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime

PREFIX = "contentpilot-"
NAME_RE = re.compile(r"^contentpilot-(\d{8})-(\d{6})\.sqlite3(\.gz)?$")
KEEP_DAILY = 7
KEEP_WEEKLY = 4
CAP_BYTES = 500 * 1024 * 1024
LOW_DISK_BYTES = 2 * 1024 ** 3


def snapshot(src: str, target: str) -> None:
    """Consistent copy of a live database to `target` (SQLite online backup), checked with integrity_check."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(target)
        try:
            source.backup(dest)
            ok = dest.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise RuntimeError(f"backup failed integrity_check: {ok}")
        finally:
            dest.close()
    finally:
        source.close()


def gzip_file(path: str, target: str) -> None:
    with open(path, "rb") as f_in, gzip.open(target, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)


def gzip_snapshot_bytes(src: str) -> bytes:
    """A fresh gzipped consistent copy of the database, in memory (for the Download backup button)."""
    tmp = tempfile.mkdtemp(prefix="cp_backup_")
    try:
        raw = os.path.join(tmp, "snap.sqlite3")
        snapshot(src, raw)
        out = os.path.join(tmp, "snap.sqlite3.gz")
        gzip_file(raw, out)
        with open(out, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def backup_filename(now: float | None = None) -> str:
    return f"{PREFIX}{time.strftime('%Y%m%d-%H%M%S', time.localtime(time.time() if now is None else now))}.sqlite3.gz"


# --- retention ------------------------------------------------------------------------------------------------

def list_backups(dest_dir: str) -> list[tuple[datetime, str]]:
    """(timestamp from the file name, path), newest first. Files that do not match the naming scheme are ignored."""
    out = []
    for p in glob.glob(os.path.join(dest_dir, f"{PREFIX}*")):
        m = NAME_RE.match(os.path.basename(p))
        if m:
            out.append((datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"), p))
    return sorted(out, reverse=True)


def plan_retention(files: list[tuple[datetime, str]]) -> tuple[list[str], list[str], list[str]]:
    """(daily, weekly_only, prune) as path lists. Newest-first input.

    Daily: the newest file of each of the 7 most recent days. Weekly: the newest file of each of the 4 most recent
    Sundays. A copy that is both counts once. The newest file is never pruned."""
    by_day: dict = {}
    for ts, p in files:
        by_day.setdefault(ts.date(), p)                       # first seen = newest of that day
    days = sorted(by_day, reverse=True)
    daily = [by_day[d] for d in days[:KEEP_DAILY]]
    sundays = [d for d in days if d.weekday() == 6][:KEEP_WEEKLY]
    weekly_only = [by_day[d] for d in sundays if by_day[d] not in daily]
    keep = set(daily) | set(weekly_only)
    prune = [p for _, p in files if p not in keep]
    return daily, weekly_only, prune


def folder_bytes(dest_dir: str) -> int:
    return sum(os.path.getsize(p) for _, p in list_backups(dest_dir))


def _oldest_first(paths: list[str]) -> list[str]:
    return sorted(paths, key=lambda p: NAME_RE.match(os.path.basename(p)).group(1, 2))


def apply_retention(dest_dir: str, cap_bytes: int = CAP_BYTES) -> dict:
    """Prune to 7 daily + 4 weekly, then to the size cap (oldest weekly copies first, then the oldest daily ones).
    The newest copy is never removed. Returns {"removed", "cap_removed", "kept", "folder_bytes"}."""
    files = list_backups(dest_dir)
    daily, weekly_only, prune = plan_retention(files)
    removed = []
    for p in prune:
        os.remove(p)
        removed.append(p)
    newest = files[0][1] if files else None
    cap_removed = []
    for p in _oldest_first(weekly_only) + _oldest_first([d for d in daily if d != newest]):
        if folder_bytes(dest_dir) <= cap_bytes:
            break
        os.remove(p)
        cap_removed.append(p)
    return {"removed": removed, "cap_removed": cap_removed, "kept": len(list_backups(dest_dir)),
            "folder_bytes": folder_bytes(dest_dir)}


def backup(src: str, dest_dir: str, now: float | None = None, cap_bytes: int = CAP_BYTES) -> dict:
    """One nightly backup: snapshot, gzip, prune. Returns apply_retention's dict plus target and size."""
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, backup_filename(now))
    raw, part = target + ".raw", target + ".part"
    try:
        snapshot(src, raw)
        gzip_file(raw, part)
        os.replace(part, target)
    finally:
        for p in (raw, part):
            if os.path.exists(p):
                os.remove(p)
    res = apply_retention(dest_dir, cap_bytes)
    res.update(target=target, size=os.path.getsize(target))
    return res


def journal_line(res: dict) -> str:
    def mb(n: int) -> str:
        return f"{n / 1024 / 1024:.1f} MB"

    line = f"backup ok, {mb(res['size'])}, {res['kept']} kept, folder {mb(res['folder_bytes'])}"
    if res["cap_removed"]:
        line += (f"; size cap reached, removed {len(res['cap_removed'])} oldest copy(ies): "
                 + ", ".join(os.path.basename(p) for p in res["cap_removed"]))
    return line


# --- disk -----------------------------------------------------------------------------------------------------

def free_disk_bytes(path: str) -> int:
    probe = path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return shutil.disk_usage(probe or ".").free


def low_disk(path: str, threshold: int = LOW_DISK_BYTES) -> bool:
    return free_disk_bytes(path) < threshold


def free_gb(path: str) -> float:
    return round(free_disk_bytes(path) / 1024 ** 3, 2)
