"""Sprint 7a-4 and the weekly backup email: question of the day, what the document gained, nudges, links, the CSVs.

Temp database, fake mail sender, no network, no model."""
import csv
import io
import sqlite3
from datetime import datetime

import pytest

from contentpilot import db
from contentpilot.copilot import digest, fit, service
from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot.rules import DAY

BASE = "https://app.example.ts.net"
ENV = {"GMAIL_USER": "me@example.com", "GMAIL_APP_PASSWORD": "pw", "DIGEST_TO": "me@example.com", "APP_BASE_URL": BASE + "/"}


def ist(y, m, d, hh=0, mm=0) -> int:
    return int(datetime(y, m, d, hh, mm, tzinfo=digest.TZ).timestamp())


FRI = ist(2026, 11, 27, 7, 30)
SUN = ist(2026, 11, 29, 18, 5)
SUN_BACKUP = ist(2026, 11, 29, 18, 12)


class Sender:
    def __init__(self):
        self.sent = []

    def __call__(self, settings, d):
        self.sent.append(d)


@pytest.fixture()
def conn():
    c = db.get_connection()
    ks.ensure_topics(c, FRI)
    yield c
    c.close()


def topic(conn, i=0):
    return ks.list_topics(conn, include_unsorted=False)[i]


def add_post(conn, sid, post_type="learning", saved=None, status="open", title=None):
    conn.execute("INSERT OR IGNORE INTO authors (id, name) VALUES (?, 'Acme')", (sid,))
    conn.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, saved_at, fetched_at, raw_text) "
                 "VALUES (?, 'linkedin', ?, ?, ?, ?, ?, 'RESUME SECRET and the post text')",
                 (sid, f"https://li/{sid}", title or f"Post {sid} about launch reviews", sid, saved or FRI - 3 * DAY, FRI))
    conn.execute("INSERT INTO post_state (source_id, post_type, status, summary, updated_at) VALUES (?, ?, ?, 's', ?)",
                 (sid, post_type, status, FRI))
    conn.commit()


def put_doc(conn, questions_by_topic: dict[int, list[str]], time_sensitive: dict[int, tuple[str, str]] | None = None):
    """Store a document whose Interview angle holds the given bullets (and optional time-sensitive ones)."""
    doc = kn.new_doc(ks.section_topics(conn), rev=1)
    for tid, qs in questions_by_topic.items():
        doc.sections[tid].parts["Interview angle"] = [kn.Bullet(q, "2026-11-20", [1]) for q in qs]
    for tid, (text, date) in (time_sensitive or {}).items():
        doc.sections[tid].parts["Time-sensitive"] = [kn.Bullet(text, date, [1])]
    ks._store_doc(conn, doc, FRI)
    conn.commit()
    return doc


def daily(conn, now, sender=None):
    s = sender or Sender()
    res = digest.deliver(conn, "daily", now, sender=s, env=ENV)
    return res, s


# --- question of the day ----------------------------------------------------------------------------------------

def test_question_rotates_without_repeats_until_all_were_shown_then_starts_again(conn):
    t0, t1 = topic(conn, 0)["id"], topic(conn, 1)["id"]
    put_doc(conn, {t0: ["How do you run a launch review? Skeleton: owners, risks, go/no-go", "Q2? Skeleton: a"], t1: ["Q3? Skeleton: b"]})
    seen = []
    for n in range(4):
        res, s = daily(conn, FRI + n * DAY)
        assert res["status"] == "sent"
        text = s.sent[0].text
        assert "LEARN: INTERVIEW QUESTION OF THE DAY" in text
        seen.append(next(q for q in ("How do you run a launch review?", "Q2?", "Q3?") if q in text))
    assert seen[:3] == ["How do you run a launch review?", "Q2?", "Q3?"] and len(set(seen[:3])) == 3
    assert seen[3] == seen[0]                                                    # every question was shown, so a new cycle begins


def test_a_failed_send_does_not_use_up_the_question_and_a_dry_build_records_nothing(conn):
    t0 = topic(conn)["id"]
    put_doc(conn, {t0: ["Only question? Skeleton: x"]})
    digest.build_daily(conn, FRI, BASE)
    assert conn.execute("SELECT COUNT(*) FROM digest_questions").fetchone()[0] == 0

    def boom(settings, d):
        raise RuntimeError("smtp down")
    assert digest.deliver(conn, "daily", FRI, sender=boom, env=ENV)["status"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM digest_questions").fetchone()[0] == 0
    assert digest.deliver(conn, "daily", FRI + 1900, sender=Sender(), env=ENV)["status"] == "sent"
    assert conn.execute("SELECT COUNT(*) FROM digest_questions").fetchone()[0] == 1


def test_no_questions_means_no_learn_block_and_an_empty_day_still_sends_nothing(conn):
    res, s = daily(conn, FRI)
    assert res["status"] == "nothing_to_send"
    put_doc(conn, {})
    add_post(conn, 1)
    res, s = daily(conn, FRI + DAY)
    assert res["status"] == "sent" and "LEARN" not in s.sent[0].text


def test_the_question_links_to_its_topic_in_the_read_tab(conn):
    t1 = topic(conn, 1)["id"]
    put_doc(conn, {t1: ["Q? Skeleton: s"]})
    _, s = daily(conn, FRI)
    assert f"{BASE}/Knowledge?topic={t1}" in s.sent[0].text and f'href="{BASE}/Knowledge?topic={t1}"' in s.sent[0].html


# --- what the document gained ---------------------------------------------------------------------------------------

def test_what_the_document_gained_counts_posts_and_links_each_topic(conn):
    t0, t1 = topic(conn, 0), topic(conn, 1)
    for i in (1, 2, 3):
        add_post(conn, i, saved=FRI - 9 * DAY)
        ks.add_to_knowledge(conn, i, [t0["id"]] if i < 3 else [t1["id"]], now=FRI - 5 * DAY)
    conn.execute("UPDATE knowledge_items SET state = 'incorporated', incorporated_in_rev = 1, updated_at = ? WHERE source_id IN (1, 3)", (FRI - DAY,))
    conn.execute("UPDATE knowledge_items SET state = 'incorporated', incorporated_in_rev = 1, updated_at = ? WHERE source_id = 2", (FRI - 20 * DAY,))
    conn.commit()
    res, s = daily(conn, FRI)
    text = s.sent[0].text
    assert "WHAT THE DOCUMENT GAINED" in text and "2 posts added to the document since your last email" in text
    assert f"{BASE}/Knowledge?topic={t0['id']}" in text and f"{BASE}/Knowledge?topic={t1['id']}" in text
    assert res["counts"]["gained"] == 2
    # the next morning nothing new happened: the block disappears
    assert digest.build_daily(conn, FRI + DAY, BASE) is None


# --- nudges only when true -----------------------------------------------------------------------------------------

def test_nudges_appear_only_when_true_and_link_to_triage_and_the_document(conn):
    t0 = topic(conn)["id"]
    _, s = daily(conn, FRI - DAY)
    assert s.sent == []                                                          # nothing true, nothing sent
    add_post(conn, 1, saved=FRI - 40 * DAY)
    add_post(conn, 2, saved=FRI - 2 * DAY)
    add_post(conn, 3, saved=FRI - DAY)
    ks.add_to_knowledge(conn, 3, [t0], now=FRI)
    conn.commit()
    put_doc(conn, {}, {t0: ("Old claim", "2026-01-01")})
    res, s = daily(conn, FRI)
    text, subject = s.sent[0].text, s.sent[0].subject
    assert "1 post waiting to be added to the document" in text
    assert f"2 posts in the Inbox, oldest 40 days\n  {BASE}/Inbox?mode=triage" in text
    assert "1 time-sensitive point may be outdated" in text
    assert "2 in Inbox" in subject and "1 to add" in subject and len(subject) < 90
    assert res["counts"]["outdated"] == 1


def test_a_current_time_sensitive_point_is_not_flagged_and_no_inbox_means_no_inbox_nudge(conn):
    t0 = topic(conn)["id"]
    put_doc(conn, {t0: ["Q? S"]}, {t0: ("Fresh claim", "2026-11-20")})
    _, s = daily(conn, FRI)
    assert "outdated" not in s.sent[0].text and "in the Inbox" not in s.sent[0].text and "WAITING FOR YOU" not in s.sent[0].text


def test_jobs_show_fit_rank_and_links(conn):
    add_post(conn, 1, "job")
    conn.execute("INSERT INTO job_tracking (source_id, user_status, updated_at) VALUES (1, 'not_started', ?)", (FRI,))
    service._store_output(conn, fit.KIND, fit.cache_key(1, "h"), fit.PROMPT_VERSION,
                          {"fit_score": 88, "reasons": ["r"], "employer": "Acme", "concern": "c"}, None, None, FRI)
    conn.commit()
    d = digest.build_daily(conn, FRI, BASE, "h")
    assert "Fit rank #1" in d.text and "fit 88" in d.text and f"{BASE}/Jobs" in d.text


def test_links_use_app_base_url_and_are_https_without_a_double_slash(conn):
    add_post(conn, 1)
    d = digest.build_daily(conn, FRI, BASE + "/")
    links = [w for w in d.text.split() if w.startswith("http")]
    assert links and all(w.startswith(BASE + "/") and "//" not in w[len("https://"):] for w in links)


# --- Sunday summary -----------------------------------------------------------------------------------------------------

def test_sunday_summary_has_the_knowledge_week(conn):
    t0, t1 = topic(conn, 0), topic(conn, 1)
    add_post(conn, 1, saved=SUN - 2 * DAY)
    ks.add_to_knowledge(conn, 1, [t0["id"]], now=SUN - 2 * DAY)
    conn.execute("UPDATE knowledge_items SET state = 'incorporated', incorporated_in_rev = 1, updated_at = ? WHERE source_id = 1", (SUN - DAY,))
    doc = kn.new_doc(ks.section_topics(conn), rev=1)
    doc.sections[t0["id"]].parts["Established"] = [kn.Bullet("A point", "2026-11-20", [1])]
    ks._store_doc(conn, doc, SUN)
    conn.commit()
    d = digest.build_weekly(conn, SUN, BASE)
    assert "This week: 1 post added to Knowledge, 1 incorporated." in d.text
    assert f"Topics that grew: {t0['name']}." in d.text
    assert t1["name"] in d.text.split("Topics still empty:")[1] and t0["name"] not in d.text.split("Topics still empty:")[1]


# --- weekly backup email ---------------------------------------------------------------------------------------------------

def test_backup_email_carries_the_document_and_two_csvs_and_never_the_database(conn):
    t0 = topic(conn)["id"]
    add_post(conn, 1, title="First post")
    ks.add_to_knowledge(conn, 1, [t0], now=FRI)
    put_doc(conn, {t0: ["Q? S"]})
    res = digest.deliver(conn, "backup", SUN_BACKUP, sender=(s := Sender()), env=ENV)
    assert res["status"] == "sent"
    mail = s.sent[0]
    names = [n for n, _, _ in mail.attachments]
    assert names == ["knowledge-document.md", "knowledge-items.csv", "saved-posts.csv"]
    assert not any(n.endswith((".sqlite3", ".gz", ".db")) for n in names)
    files = {n: b for n, b, _ in mail.attachments}
    assert files["knowledge-document.md"].decode().startswith("<!-- cp-doc rev=1")
    items = list(csv.reader(io.StringIO(files["knowledge-items.csv"].decode())))
    assert items[0] == ["post_id", "topics", "state", "incorporated_in_revision"] and items[1][0] == "1" and items[1][2] == "pending"
    posts = list(csv.reader(io.StringIO(files["saved-posts.csv"].decode())))
    assert posts[0] == ["post_id", "url", "type", "status"] and posts[1][:2] == ["1", "https://li/1"]
    blob = b"".join(files.values()) + mail.text.encode()
    assert b"RESUME SECRET" not in blob and b"pw" not in mail.text.encode() and b"GMAIL_APP_PASSWORD" not in blob
    assert "database itself is not attached" in mail.text


def test_backup_email_is_once_per_week_after_the_summary_and_retries_a_failure(conn):
    s = Sender()
    assert digest.deliver(conn, "backup", SUN - 600, sender=s, env=ENV)["status"] == "not_due"        # 18:05, summary time
    assert digest.deliver(conn, "backup", ist(2026, 11, 28, 18, 30), sender=s, env=ENV)["status"] == "not_due"   # Saturday
    bad = lambda settings, d: (_ for _ in ()).throw(RuntimeError("smtp down"))
    assert digest.deliver(conn, "backup", SUN_BACKUP, sender=bad, env=ENV)["status"] == "failed"
    assert digest.deliver(conn, "backup", SUN_BACKUP + 60, sender=s, env=ENV)["status"] == "already_done"
    assert digest.deliver(conn, "backup", SUN_BACKUP + 1900, sender=s, env=ENV)["status"] == "sent"
    assert digest.deliver(conn, "backup", SUN_BACKUP + 4000, sender=s, env=ENV)["status"] == "already_done"
    assert len(s.sent) == 1


def test_an_attachment_over_15_mb_is_skipped_and_the_email_says_so(conn, monkeypatch):
    from contentpilot.copilot import digest_learn as learn
    monkeypatch.setattr(learn, "MAX_ATTACHMENT_BYTES", 10)
    d = digest.build_backup(conn, SUN_BACKUP, BASE)
    assert d.attachments == [] and "Skipped because it was over 15 MB: knowledge-document.md" in d.text
    assert d.counts["skipped"] == 3


def test_low_disk_is_mentioned_in_the_backup_email_and_the_weekly_summary(conn, monkeypatch):
    from contentpilot import backup as bk
    monkeypatch.setattr(bk, "free_disk_bytes", lambda p: 1 * 1024 ** 3)
    assert "LOW" in digest.build_backup(conn, SUN_BACKUP, BASE).text
    assert "LOW" in digest.build_weekly(conn, SUN, BASE).text
    monkeypatch.setattr(bk, "free_disk_bytes", lambda p: 50 * 1024 ** 3)
    assert "LOW" not in digest.build_weekly(conn, SUN, BASE).text and "50.0 GB free" in digest.build_backup(conn, SUN_BACKUP, BASE).text


def test_the_real_sender_attaches_the_files(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            pass

        def send_message(self, msg):
            sent["msg"] = msg

    monkeypatch.setattr(digest.smtplib, "SMTP_SSL", FakeSMTP)
    d = digest.Digest("backup", "s", "t", "<p>t</p>", attachments=[("a.csv", b"x,y\n", "text/csv")])
    digest.send_gmail({"GMAIL_USER": "a@b", "GMAIL_APP_PASSWORD": "p", "DIGEST_TO": "c@d"}, d)
    assert [p.get_filename() for p in sent["msg"].iter_attachments()] == ["a.csv"]


# --- send_digest --check -------------------------------------------------------------------------------------------------

def test_check_reports_each_missing_setting_by_name_and_sends_nothing(monkeypatch, capsys):
    from scripts import send_digest
    for k in digest.REQUIRED_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(send_digest, "load_dotenv", lambda: None)
    monkeypatch.setenv("GMAIL_USER", "me@example.com")
    monkeypatch.setattr(digest.smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("must not open SMTP when settings are missing"))
    assert send_digest.main(["--check"]) == 2
    out = capsys.readouterr().out
    assert "MISSING in .env: GMAIL_APP_PASSWORD, DIGEST_TO, APP_BASE_URL" in out and "Set: GMAIL_USER" in out and "me@example.com" not in out


def test_check_with_complete_settings_sends_one_labelled_test_email(monkeypatch, capsys):
    from scripts import send_digest
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(send_digest, "load_dotenv", lambda: None)
    sent = []
    monkeypatch.setattr(digest, "send_gmail", lambda settings, d: sent.append(d))
    assert send_digest.main(["--check"]) == 0
    assert len(sent) == 1 and sent[0].subject.startswith("[TEST]")
    assert "pw" not in capsys.readouterr().out
    sent.clear()
    assert send_digest.main(["--check", "--no-send"]) == 0 and sent == []


def test_check_flags_a_malformed_base_url(monkeypatch, capsys):
    from scripts import send_digest
    monkeypatch.setattr(send_digest, "load_dotenv", lambda: None)
    for k, v in {**ENV, "APP_BASE_URL": "app.example.ts.net"}.items():
        monkeypatch.setenv(k, v)
    assert send_digest.main(["--check", "--no-send"]) == 2
    assert "APP_BASE_URL must start with https://" in capsys.readouterr().out


def test_migration_13_keeps_old_digest_rows(tmp_path, monkeypatch):
    p = tmp_path / "old.sqlite3"
    monkeypatch.setattr(db, "_DB_PATH", str(p))
    saved = dict(db._MIGRATIONS)
    monkeypatch.setattr(db, "_MIGRATIONS", {k: v for k, v in saved.items() if k < 13})
    c = db.get_connection()
    c.execute("INSERT INTO digest_log (kind, day, status, items, created_at, updated_at) VALUES ('daily', '2026-11-27', 'sent', 2, 1, 1)")
    c.commit()
    c.close()
    monkeypatch.setattr(db, "_MIGRATIONS", saved)
    c = db.get_connection()
    assert c.execute("SELECT kind, day, status, items FROM digest_log").fetchall()[0][:] == ("daily", "2026-11-27", "sent", 2)
    c.execute("INSERT INTO digest_log (kind, day, status, created_at, updated_at) VALUES ('backup', '2026-11-29', 'sent', 1, 1)")
    assert c.execute("SELECT COUNT(*) FROM digest_questions").fetchone()[0] == 0
    c.close()
