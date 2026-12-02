"""Nightly database backup: a consistent SQLite snapshot, gzipped, with 7 daily + 4 weekly (Sunday) copies kept
and the folder capped at 500 MB. Run nightly on the VM.

    python -m scripts.backup_db                       # data/contentpilot.sqlite3 -> ~/contentpilot-backups
    python -m scripts.backup_db --dest DIR --cap-mb 500

Safe while the app is running (SQLite's backup API copies a consistent snapshot). Writes one line to the journal per
run, for example "backup ok, 3.1 MB, 11 kept, folder 34 MB", and exits non-zero (so systemd marks the unit failed)
when anything goes wrong. Restore and the check: see deploy/README-vm.md and scripts/restore_check.py.
"""
import argparse
import os
import sys

from contentpilot import backup as bk
from contentpilot import config


def backup(src: str, dest_dir: str, keep_days: int | None = None, now: float | None = None, cap_mb: int = 500):
    """(target, removed) for the scripts that back up before they change anything. keep_days is ignored: the
    policy is 7 daily + 4 weekly, see contentpilot/backup.py."""
    res = bk.backup(src, dest_dir, now=now, cap_bytes=cap_mb * 1024 * 1024)
    return res["target"], res["removed"] + res["cap_removed"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=config.DB_PATH)
    parser.add_argument("--dest", default=os.path.expanduser("~/contentpilot-backups"))
    parser.add_argument("--cap-mb", type=int, default=500)
    args = parser.parse_args(argv)
    try:
        print(bk.journal_line(bk.backup(args.src, args.dest, cap_bytes=args.cap_mb * 1024 * 1024)), flush=True)
    except Exception as exc:
        print(f"backup FAILED: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
