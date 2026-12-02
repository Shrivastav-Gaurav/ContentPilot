"""Load (or remove) 14 sample posts for trying the Knowledge export/import round trip with Claude.

    python -m scripts.v3_knowledge_sample --load           # posts appear in the Inbox (no model call)
    python -m scripts.v3_knowledge_sample --load --tag     # ...and are already added to Knowledge with topics
    python -m scripts.v3_knowledge_sample --remove         # delete them and everything about them

The set has: a known conflict (posts 3 and 4), an outdated tool claim (5, dated March 2026), a promotional post (6),
a thin hot take (7), pure engineering internals (12), the same post saved twice (5 and 14, two URLs), and a post
whose text tries to give the model instructions (13). All use https://sample.invalid/ links.

Use a scratch database, not your real one: it refuses to load into a database that already holds other posts
unless you pass --force. No API call is made. Source file: tests/fixtures/knowledge_sample_posts.json.
"""
import argparse
import json
import os
import time
from datetime import datetime, timezone

from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import search, service
from contentpilot.copilot.rules import DAY
from contentpilot.db import get_connection

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures",
                       "knowledge_sample_posts.json")
PREFIX = "https://sample.invalid/p/"
JINA = ("Title: {title}\n\nURL Source: {url}\n\nPublished Time: {published}\n\nMarkdown Content:\n"
        "## {author}’s Post\n\n{body}")


TESTSET = os.path.join(os.path.dirname(FIXTURE), "knowledge_testset", "posts.json")


def load_posts(fixture: str | None = None) -> list[dict]:
    """The 14-post sample by default; pass TESTSET for the 15-post Sprint 6b quality set."""
    with open(fixture or FIXTURE, encoding="utf-8") as f:
        return json.load(f)


def sample_ids(conn) -> list[int]:
    return [r["id"] for r in conn.execute("SELECT id FROM sources WHERE canonical_url LIKE ?", (PREFIX + "%",))]


def load(conn, tag: bool = False, force: bool = False, now: int | None = None, fixture: str | None = None) -> dict:
    now = int(time.time()) if now is None else now
    others = conn.execute("SELECT COUNT(*) FROM sources WHERE canonical_url NOT LIKE ?", (PREFIX + "%",)).fetchone()[0]
    if others and not force:
        raise SystemExit(f"This database already holds {others} other post(s). Use a scratch database "
                         "(delete or move data/contentpilot.sqlite3 first), or pass --force.")
    ks.ensure_topics(conn, now)
    by_name = {t["name"]: t["id"] for t in ks.list_topics(conn, include_unsorted=False)}
    added = tagged = 0
    for p in load_posts(fixture):
        url = f"{PREFIX}{p['n']}"
        if conn.execute("SELECT 1 FROM sources WHERE canonical_url = ?", (url,)).fetchone():
            continue
        published = datetime.fromisoformat(p["published"]).replace(tzinfo=timezone.utc)
        aid = conn.execute("INSERT INTO authors (name) VALUES (?)", (p["author"],)).lastrowid
        sid = conn.execute(
            "INSERT INTO sources (source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
            "VALUES ('linkedin', ?, ?, ?, ?, ?, ?, ?)",
            (url, p["title"], aid, JINA.format(title=p["title"], url=url, published=p["published"], author=p["author"],
                                               body=p["body"]),
             int(published.timestamp()), now - (15 - p["n"]) * DAY // 2, now)).lastrowid
        conn.execute("INSERT INTO post_state (source_id, post_type, status, summary, suggested_action, due_at, updated_at) "
                     "VALUES (?, 'learning', 'open', ?, 'Add to Knowledge', ?, ?)", (sid, p["title"], now, now))
        search.index_source(conn, sid)
        added += 1
        if tag:
            topic_ids = [by_name[n] for n in p["topics"] if n in by_name]
            ks.add_to_knowledge(conn, sid, topic_ids, llm=_no_model, now=now)
            tagged += 1
    return {"added": added, "tagged": tagged}


def _no_model(system, user):
    raise RuntimeError("the sample loader never calls a model")


def remove(conn) -> int:
    ids = sample_ids(conn)
    for sid in ids:
        for table in ("knowledge_item_topics", "knowledge_items", "post_state", "actions", "job_tracking", "prep_notes",
                      "posts_fts", "embeddings"):
            col = {"embeddings": "item_id"}.get(table, "source_id")
            conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (sid,))
        conn.execute("DELETE FROM sources WHERE id = ?", (sid,))
    return len(ids)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--load", action="store_true")
    g.add_argument("--remove", action="store_true")
    ap.add_argument("--tag", action="store_true", help="with --load: also add them to Knowledge with their topics")
    ap.add_argument("--force", action="store_true", help="load into a database that already has other posts")
    args = ap.parse_args()
    conn = get_connection()
    try:
        if args.load:
            res = load(conn, tag=args.tag, force=args.force)
            print(f"Loaded {res['added']} sample post(s)" + (f", {res['tagged']} added to Knowledge." if args.tag else "."))
        else:
            print(f"Removed {remove(conn)} sample post(s).")
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
