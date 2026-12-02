"""Data for the reading-habit parts of the daily email, the Sunday summary and the weekly backup email.

Database only: no model, no network, and nothing here writes except record_question (called once an email was sent).
digest.py turns these into text and HTML.
"""
import csv
import hashlib
import io
from datetime import date

from contentpilot.copilot import knowledge as kn
from contentpilot.copilot.rules import DAY

INTERVIEW = "Interview angle"
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024


# --- the document, read-only -------------------------------------------------------------------------------------

def read_doc(conn) -> kn.Doc | None:
    """The stored document, parsed, without creating anything (get_doc would write). None when there is none or it
    does not parse."""
    row = conn.execute("SELECT text FROM knowledge_doc WHERE id = 1").fetchone()
    if row is None:
        return None
    try:
        return kn.parse(row["text"])
    except Exception:
        return None


def topic_names(conn) -> dict[int, str]:
    return {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM knowledge_topics WHERE is_system = 0 AND merged_into IS NULL")}


def outdated_days(conn) -> int:
    row = conn.execute("SELECT value FROM settings WHERE key = 'knowledge.outdated_days'").fetchone()
    try:
        return max(1, int(row["value"])) if row else kn.OUTDATED_DAYS
    except (TypeError, ValueError):
        return kn.OUTDATED_DAYS


def outdated_count(conn, doc: kn.Doc | None, today: date) -> int:
    if doc is None:
        return 0
    days = outdated_days(conn)
    return sum(1 for sec in doc.sections.values() for b in sec.parts[kn.TIME_SENSITIVE]
               if kn.is_outdated(b, kn.TIME_SENSITIVE, today, days))


# --- interview question of the day -------------------------------------------------------------------------------

def interview_questions(doc: kn.Doc | None) -> list[dict]:
    """Every Interview angle bullet, in document order. The bullet already holds the question and its skeleton."""
    out = []
    for tid, sec in (doc.sections.items() if doc else []):
        for b in sec.parts[INTERVIEW]:
            key = hashlib.sha1(f"{tid}|{b.text}".encode("utf-8")).hexdigest()[:16]
            out.append({"key": key, "topic_id": tid, "heading": sec.heading, "text": b.text})
    return out


def _shown(conn) -> set[str]:
    return {r["qkey"] for r in conn.execute("SELECT qkey FROM digest_questions")}


def pick_question(conn, doc: kn.Doc | None) -> dict | None:
    """The next question nobody has been shown yet; once all were shown, the cycle starts again. Read-only."""
    qs = interview_questions(doc)
    if not qs:
        return None
    shown = _shown(conn)
    fresh = [q for q in qs if q["key"] not in shown]
    return (fresh or qs)[0]


def record_question(conn, q: dict, day: str, now: int) -> None:
    """Remember a question as shown (called after the email was sent). A finished cycle is cleared first."""
    shown = _shown(conn)
    if shown and {k for k in (x["key"] for x in interview_questions(read_doc(conn)))} <= shown:
        conn.execute("DELETE FROM digest_questions")
    conn.execute("INSERT OR REPLACE INTO digest_questions (qkey, topic_id, shown_day, shown_at) VALUES (?, ?, ?, ?)",
                 (q["key"], q["topic_id"], day, now))


# --- what the document gained, and the week -----------------------------------------------------------------------

def last_sent_at(conn, kind: str, before_day: str) -> int | None:
    row = conn.execute("SELECT MAX(updated_at) AS t FROM digest_log WHERE kind = ? AND status = 'sent' AND day < ?",
                       (kind, before_day)).fetchone()
    return row["t"] if row and row["t"] else None


def gained_since(conn, since: int) -> dict:
    """Posts folded into the document since `since`, and the (real) topics they belong to, in topic order."""
    ids = [r["source_id"] for r in conn.execute(
        "SELECT source_id FROM knowledge_items WHERE state = 'incorporated' AND updated_at >= ?", (since,))]
    topics: dict[int, str] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in conn.execute(
                f"SELECT DISTINCT t.id, t.name, t.sort_order FROM knowledge_item_topics it JOIN knowledge_topics t ON t.id = it.topic_id "
                f"WHERE t.is_system = 0 AND t.merged_into IS NULL AND it.source_id IN ({','.join('?' * len(chunk))}) ORDER BY t.sort_order, t.id", chunk):
            topics[r["id"]] = r["name"]
    return {"posts": len(ids), "topics": list(topics.items())}


def week_knowledge(conn, now: int) -> dict:
    """The knowledge half of 'This week': posts added to Knowledge, posts incorporated, topics that grew, topics still empty."""
    since = now - 7 * DAY
    added = conn.execute("SELECT COUNT(*) FROM knowledge_items WHERE added_at >= ?", (since,)).fetchone()[0]
    gained = gained_since(conn, since)
    doc = read_doc(conn)
    names = topic_names(conn)
    empty = [name for tid, name in names.items()
             if doc is None or tid not in doc.sections or not any(doc.sections[tid].parts[p] for p in kn.PARTS)]
    return {"added": added, "incorporated": gained["posts"], "grew": [n for _, n in gained["topics"]], "empty": empty}


# --- nudges ---------------------------------------------------------------------------------------------------------

def inbox_waiting(conn, now: int) -> tuple[int, int]:
    """(open posts in the Inbox, age in days of the oldest by saved date)."""
    from contentpilot.copilot import service
    rows = service.list_inbox(conn, now)
    saved = [r["saved_ts"] for r in rows if r["saved_ts"]]
    return len(rows), (max(0, (now - min(saved)) // DAY) if saved else 0)


def batch_waiting(conn) -> int:
    from contentpilot.copilot import knowledge_service as ks
    return ks.pending_counts(conn)["batch"]


# --- the weekly backup email: what is attached ----------------------------------------------------------------------

def _csv(header: list[str], rows) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def items_csv(conn) -> bytes:
    """post id, topics, state, incorporated revision. Nothing else."""
    rows = []
    for r in conn.execute("SELECT source_id, state, incorporated_in_rev FROM knowledge_items ORDER BY source_id"):
        topics = [t["name"] for t in conn.execute(
            "SELECT t.name FROM knowledge_item_topics it JOIN knowledge_topics t ON t.id = it.topic_id WHERE it.source_id = ? "
            "ORDER BY t.sort_order, t.id", (r["source_id"],))]
        rows.append([r["source_id"], "; ".join(topics), r["state"], r["incorporated_in_rev"] if r["incorporated_in_rev"] is not None else ""])
    return _csv(["post_id", "topics", "state", "incorporated_in_revision"], rows)


def posts_csv(conn) -> bytes:
    """post id, URL, status. The post text is not included."""
    rows = [[r["id"], r["canonical_url"], r["post_type"] or "", r["status"] or ""] for r in conn.execute(
        "SELECT s.id, s.canonical_url, ps.post_type, ps.status FROM sources s LEFT JOIN post_state ps ON ps.source_id = s.id "
        "ORDER BY s.id")]
    return _csv(["post_id", "url", "type", "status"], rows)


def backup_attachments(conn) -> tuple[list[tuple[str, bytes, str]], list[str]]:
    """([(filename, bytes, mime)], names skipped for being over 15 MB). The database itself is never attached."""
    row = conn.execute("SELECT text FROM knowledge_doc WHERE id = 1").fetchone()
    doc_text = (row["text"] if row else "(There is no knowledge document yet.)\n").encode("utf-8")
    files = [("knowledge-document.md", doc_text, "text/markdown"),
             ("knowledge-items.csv", items_csv(conn), "text/csv"),
             ("saved-posts.csv", posts_csv(conn), "text/csv")]
    ok = [f for f in files if len(f[1]) <= MAX_ATTACHMENT_BYTES]
    return ok, [f[0] for f in files if len(f[1]) > MAX_ATTACHMENT_BYTES]
