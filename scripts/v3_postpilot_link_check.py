"""Build the 'Open PostPilot' link for three sample posts and print what is in each. Nothing is sent anywhere.

    python -m scripts.v3_postpilot_link_check            # three made-up posts in a temporary database
    python -m scripts.v3_postpilot_link_check --real     # the first three post ideas in your real database (read only)

Flags a link over 8,000 characters (service.POSTPILOT_LINK_WARN). PostPilot reads ?idea= from the query and
#src=<json {name,url,text}> from the fragment (server/public/app.js); this script checks our side of that.
"""
import argparse
import os
import sys
import tempfile
from urllib.parse import parse_qs, unquote, urlsplit

from contentpilot import db
from contentpilot.copilot import service

LONG_BODY = ("A launch review only works when the owner of every risk is named in the room. " * 60)[:3400]


def _page(body: str) -> str:
    return f"Markdown Content:\nReport this post\n{body}\n\n[Like](https://x)"


SAMPLES = [
    (1, "Short idea", "Why standups fail", _page("Standups fail when nobody owns the follow-up.")),
    (2, "Medium idea", "Roadmaps as bets, not promises", _page("Treat each roadmap line as a bet.\n\n" + "It has odds. " * 40)),
    (3, "Long post", "Launch reviews that actually find risks " * 8, _page(LONG_BODY)),
]


def _seed(conn) -> list[int]:
    for sid, name, title, raw in SAMPLES:
        conn.execute("INSERT INTO authors (id, name) VALUES (?, ?)", (sid, name))
        conn.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, fetch_status) "
                     "VALUES (?, 'linkedin', ?, ?, ?, ?, 'ok')", (sid, f"https://www.linkedin.com/posts/sample-{sid}", title, sid, raw))
        conn.execute("INSERT INTO post_state (source_id, post_type, status, summary, suggested_action) VALUES (?, 'post_idea', 'open', ?, ?)",
                     (sid, "summary", "React: share what you do differently"))
    conn.commit()
    return [s[0] for s in SAMPLES]


def check(conn, ids: list[int]) -> list[dict]:
    rows = []
    for sid in ids:
        info = service.postpilot_link_info(conn, sid)
        parts = urlsplit(info["url"])
        info["idea_in_query"] = bool(parse_qs(parts.query).get("idea"))
        info["fragment_is_src"] = parts.fragment.startswith("src=")
        info["id"] = sid
        rows.append(info)
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", action="store_true", help="use the first three post ideas of the configured database")
    args = ap.parse_args(argv)
    tmp = None
    if not args.real:
        tmp = tempfile.mkdtemp(prefix="cp_ppcheck_")
        db._DB_PATH = os.path.join(tmp, "check.sqlite3")
    conn = db.get_connection()
    try:
        ids = ([r[0] for r in conn.execute("SELECT source_id FROM post_state WHERE post_type = 'post_idea' ORDER BY source_id LIMIT 3")]
               if args.real else _seed(conn))
        if not ids:
            print("No post ideas found.")
            return 1
        print(f"PostPilot UI: {service.config.postpilot_ui_url()}")
        bad = 0
        for r in check(conn, ids):
            flag = "TOO LONG" if r["too_long"] else "ok"
            print(f"P{r['id']}: idea {r['idea_chars']} chars (in ?idea=: {r['idea_in_query']}), "
                  f"source text {'yes, ' + str(r['source_chars']) + ' chars' if r['has_source_text'] else 'NO'}, "
                  f"source URL {'yes' if r['has_source_url'] else 'NO'}, link {r['link_chars']} chars  [{flag}]")
            bad += r["too_long"]
        print(f"\n{bad} link(s) over {service.POSTPILOT_LINK_WARN:,} characters." if bad else "\nAll links are within the limit.")
        return 1 if bad else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
