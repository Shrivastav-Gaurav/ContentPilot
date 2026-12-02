"""Check that a backup is good, without restoring it: opens it read-only, runs PRAGMA integrity_check, parses the
knowledge document and prints counts.

    python -m scripts.restore_check --file ~/contentpilot-backups/contentpilot-20261202-033000.sqlite3.gz

Works on the gzipped backups and on plain .sqlite3 files, never writes to the backup (a gzipped file is unpacked
to a temporary copy that is deleted afterwards). Exit code 0 = good, 1 = not good (the reason is printed).
"""
import argparse
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile

from contentpilot.copilot import knowledge as kn


def check(path: str) -> dict:
    """{"ok": bool, "problems": [...], "posts", "items", "revision", "sections", "citations"}. Never raises."""
    out = {"ok": False, "problems": [], "posts": None, "items": None, "revision": None, "sections": None, "citations": None}
    if not os.path.isfile(path):
        out["problems"].append(f"no such file: {path}")
        return out
    tmp = None
    try:
        db_path = path
        if path.endswith(".gz"):
            tmp = tempfile.mkdtemp(prefix="cp_restore_check_")
            db_path = os.path.join(tmp, "unpacked.sqlite3")
            try:
                with gzip.open(path, "rb") as f_in, open(db_path, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out)
            except (OSError, EOFError) as exc:
                out["problems"].append(f"not a valid gzip file ({type(exc).__name__}: {exc})")
                return out
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            out["problems"].append(f"cannot open as a database: {exc}")
            return out
        try:
            try:
                result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                out["problems"].append(f"not a SQLite database or damaged: {exc}")
                return out
            if result != "ok":
                out["problems"].append(f"integrity_check failed: {result}")
            for key, sql in (("posts", "SELECT COUNT(*) FROM sources"), ("items", "SELECT COUNT(*) FROM knowledge_items")):
                try:
                    out[key] = conn.execute(sql).fetchone()[0]
                except sqlite3.DatabaseError as exc:
                    out["problems"].append(f"cannot count {key}: {exc}")
            try:
                row = conn.execute("SELECT text, revision FROM knowledge_doc WHERE id = 1").fetchone()
            except sqlite3.DatabaseError as exc:
                row = None
                out["problems"].append(f"cannot read the knowledge document: {exc}")
            if row is not None:
                try:
                    doc = kn.parse(row[0])
                    out.update(revision=row[1], sections=len(doc.sections), citations=len(doc.cited()))
                except Exception as exc:
                    out["problems"].append(f"the knowledge document does not parse: {exc}")
            else:
                out["revision"] = 0                                 # no document yet is fine on a fresh install
        finally:
            conn.close()
    except Exception as exc:
        out["problems"].append(f"{type(exc).__name__}: {exc}")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    out["ok"] = not out["problems"]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", required=True, help="a backup (.sqlite3.gz or .sqlite3)")
    args = ap.parse_args(argv)
    res = check(args.file)
    if res["ok"]:
        print(f"BACKUP GOOD: {args.file}\n  integrity_check: ok\n  posts: {res['posts']}\n  knowledge items: {res['items']}\n"
              f"  knowledge document: revision {res['revision']}, {res['sections']} section(s), {res['citations']} cited post(s)")
        return 0
    print(f"BACKUP NOT GOOD: {args.file}")
    for p in res["problems"]:
        print(f"  - {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
