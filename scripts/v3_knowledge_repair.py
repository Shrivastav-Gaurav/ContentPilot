"""One-off repair for chained 'Restore previous': find posts marked incorporated that the current document no
longer cites (and does not list in a removed or excluded note) and put them back to pending.

    python -m scripts.v3_knowledge_repair              # dry run (default): list what would change
    python -m scripts.v3_knowledge_repair --apply      # back the database up, then change them
    python -m scripts.v3_knowledge_repair --apply --backup-dir DIR

Safe to run twice: once the posts are pending, there is nothing left to change.
"""
import argparse
import os
import time

from contentpilot import config
from contentpilot.copilot import knowledge_service as ks
from contentpilot.db import get_connection
from scripts.backup_db import backup


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="list the posts it would change (the default)")
    mode.add_argument("--apply", action="store_true", help="back up the database, then change them")
    ap.add_argument("--backup-dir", default=os.path.expanduser("~/contentpilot-backups"))
    args = ap.parse_args()

    conn = get_connection()
    try:
        ids = ks.find_orphans(conn, ks.get_doc(conn))
        titles = {r["id"]: r["title"] for r in conn.execute("SELECT id, title FROM sources")}
        verb = "Would put back to pending" if not args.apply else "Putting back to pending"
        print(f"{verb}: {len(ids)} post(s)")
        for i in ids:
            print(f"  P{i}  {titles.get(i) or ''}")
        if not args.apply:
            print("Dry run: nothing changed. Run again with --apply to change them.")
            return
        if not ids:
            print("Nothing to do.")
            return
        target, _ = backup(config.DB_PATH, args.backup_dir, keep_days=7)
        print(f"Backup written first: {target}")
        n = len(ks.requeue_orphans(conn, ks.get_doc(conn), int(time.time())))
        conn.commit()
        print(f"Done: {n} post(s) are pending again and will be in the next export.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
