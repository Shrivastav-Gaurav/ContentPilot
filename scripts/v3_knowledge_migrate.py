"""One-time, re-runnable: bring your Prep Notebook posts and data/notes.md into Knowledge.

    python -m scripts.v3_knowledge_migrate [--backup-dir DIR] [--notes PATH]

Backs the database up first (scripts/backup_db.py), then:
- posts you filed under Prep topics become pending items in the matching topics;
- notes.md entries whose link matches a post become pending items tagged Unsorted;
- notes.md entries with no matching post go to the document's 'Imported notes' appendix.
Running it again adds nothing twice. Prep notes, answers and notes.md themselves are left as they are.
"""
import argparse
import os

from contentpilot import config
from contentpilot.copilot import knowledge_service as ks
from contentpilot.db import get_connection
from scripts.backup_db import backup


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backup-dir", default=os.path.expanduser("~/contentpilot-backups"))
    ap.add_argument("--notes", default=None, help="notes file (default data/notes.md)")
    args = ap.parse_args()
    target, _ = backup(config.DB_PATH, args.backup_dir, keep_days=7)
    print(f"Backup written first: {target}")
    conn = get_connection()
    try:
        res = ks.migrate_legacy(conn, args.notes)
        conn.commit()
    finally:
        conn.close()
    print(f"Prep posts brought in: {res['prep_items_created']} (topic links: {res['prep_links']}); "
          f"notes.md posts brought in: {res['notes_items_created']}; appendix lines added: {res['appendix_lines']}")


if __name__ == "__main__":
    main()
