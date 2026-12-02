"""Sprint 6a: the pages load and the main buttons work (Streamlit's AppTest, temp database, no model, no network)."""
import os
import time

import pytest

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest

from contentpilot import config
from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import service

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = 86_400
INC = "Incident management and postmortems"


@pytest.fixture(autouse=True)
def _no_personal_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))          # no resume, no notes.md from the real data folder


@pytest.fixture()
def seeded():
    from contentpilot import db
    now = int(time.time())
    c = db.get_connection()
    kinds = ["learning", "post_idea", "job", "tool"]
    for i, kind in enumerate(kinds, start=1):
        c.execute("INSERT INTO authors (id, name) VALUES (?, ?)", (i, f"Author {i}"))
        c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
                  "VALUES (?, 'linkedin', ?, ?, ?, 'Markdown Content:\nBody text here.', ?, ?, ?)",
                  (i, f"https://li/{i}", f"A reasonably long title {i}", i, now - 20 * DAY, now - (i * 20) * DAY, now))
        c.execute("INSERT INTO post_state (source_id, post_type, status, summary, suggested_action, due_at) "
                  "VALUES (?, ?, 'open', ?, 'React: something', ?)", (i, kind, f"Summary {i} of the post", now - DAY))
    c.commit()
    ks.ensure_topics(c, now)
    c.close()
    return now


def run(page):
    at = AppTest.from_file(os.path.join(ROOT, page), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def labels(at):
    return [b.label for b in at.button]


def test_inbox_buttons_per_post_type_and_30d_tag(seeded):
    at = run("pages/1_Inbox.py")
    ls = labels(at)
    assert ls.count("Add to Knowledge") == 4                       # one on every post type
    assert "File to Prep" not in ls and "Save to notes file" not in ls
    assert {"Shortlist", "Park", "Send to PostPilot"} <= set(ls)
    assert [s.label for s in at.selectbox][:2] == ["Sort by", "Saved within"]
    text = " ".join(m.value for m in at.markdown)
    assert "30d+" in text                                           # posts 2-4 were saved more than 30 days ago


def test_add_to_knowledge_with_picked_topics_clears_the_row_from_the_inbox(seeded):
    at = run("pages/1_Inbox.py")
    at.multiselect(key="ktopics_1").set_value([INC]).run()
    next(b for b in at.button if b.key == "1_knowledge_add").click().run()
    assert not at.exception
    with service.transaction() as conn:
        assert ks.get_item(conn, 1)["topics"][0]["name"] == INC
        assert 1 not in {r["source_id"] for r in service.list_inbox(conn, int(time.time()))}
    assert any("Added to Knowledge" in s.value for s in at.success)


def test_sort_and_saved_within_apply_and_are_remembered(seeded):
    at = run("pages/1_Inbox.py")
    at.selectbox(key="list_within_w").select(30).run()
    assert not at.exception
    rows = [k for k in (b.key for b in at.button) if k and k.endswith("_read")]
    assert rows == ["1_read"]                                       # only post 1 (saved 20 days ago) is within 30 days
    assert at.session_state["list_within"] == 30


def test_jobs_done_log_home_prep_load(seeded):
    for page in ("pages/4_Jobs.py", "pages/3_Done_log.py", "Home.py"):
        run(page)
    prep = run("pages/5_Prep_Notebook.py")
    assert not any("retired" in t.value for t in prep.title)


def test_knowledge_page_export_flow(seeded):
    with service.transaction() as conn:
        ks.add_to_knowledge(conn, 1, [ks.list_topics(conn)[1]["id"]])
    at = run("pages/6_Knowledge.py")
    assert [m.label for m in at.metric] == ["Revision", "In next batch", "Unsorted", "Excluded"]
    assert at.metric[1].value == "1"
    next(b for b in at.button if b.label == "Export for Claude").click().run()
    assert not at.exception
    ex = at.session_state["kn_export"]
    assert ex["export_id"] == "EX-0001" and ex["post_ids"] == [1] and "<post id=\"P1\"" in ex["text"]
    assert any("EX-0001" in s.value for s in at.success)


def test_knowledge_import_shows_errors_for_a_bad_file_and_changes_nothing(seeded):
    at = run("pages/6_Knowledge.py")
    with service.transaction() as conn:
        before = ks.get_doc(conn).render()
        res = ks.preview_import(conn, "not a document at all")
    assert not res.can_apply and "markers" in res.reasons[0]
    with service.transaction() as conn:
        assert ks.get_doc(conn).render() == before


def test_prep_notebook_retires_after_the_first_import(seeded):
    with service.transaction() as conn:
        ks._set_setting(conn, ks.FIRST_IMPORT_KEY, "1")
    at = run("pages/5_Prep_Notebook.py")
    assert any("retired" in t.value for t in at.title)
    home = run("Home.py")
    link_labels = [e.proto.label for e in home.get("page_link")]
    assert any("Knowledge" in x for x in link_labels) and not any("Prep Notebook" in x for x in link_labels)


def test_jobs_page_labels_rank_as_fit_rank_and_does_not_use_it_as_list_position(seeded):
    from contentpilot import db
    now = seeded
    c = db.get_connection()
    c.execute("INSERT INTO authors (id, name) VALUES (9, 'Author 9')")
    c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
              "VALUES (9, 'linkedin', 'https://li/9', 'An older job post but saved later', 9, 'Markdown Content:\nBody', ?, ?, ?)",
              (now - 40 * DAY, now - DAY, now))
    c.execute("INSERT INTO post_state (source_id, post_type, status, summary, due_at) VALUES (9, 'job', 'open', 'Job nine summary', ?)", (now,))
    c.execute("INSERT INTO job_tracking (source_id, user_status) VALUES (9, 'not_started')")
    c.commit()
    c.close()
    at = run("pages/4_Jobs.py")
    text = [m.value for m in at.markdown]
    badges = [t for t in text if "Fit rank #" in t]
    assert len(badges) == 2
    assert "Fit rank #2" in badges[0] and "Fit rank #1" in badges[1]          # list is newest-saved first; rank is by fit
    assert not any(t.startswith("**1. ") or t.startswith("**2. ") for t in text)  # no number that reads like a position


def test_outdated_flag_depends_on_today_not_on_anything_stored(conn_for_flag=None):
    from datetime import date
    from contentpilot.copilot import knowledge as kn
    sec = kn.Section(2, "Tools")
    sec.parts["Time-sensitive"] = [kn.Bullet("Model Alpha costs $0.50", "2026-03-04", [5])]
    stored = sec.render()
    assert "outdated" not in stored.lower()                                           # never written into the document
    assert "May be outdated" not in kn.section_markdown(sec, date(2026, 5, 1))        # 58 days: fresh
    assert "May be outdated" in kn.section_markdown(sec, date(2026, 6, 15))           # 103 days: flagged
    assert "May be outdated" not in kn.section_markdown(sec, date(2026, 6, 15), outdated_days=180)   # the setting
    assert sec.render() == stored                                                     # displaying changed nothing


def test_knowledge_update_tab_has_the_three_paths_an_explainer_each_and_a_last_run_line(seeded, monkeypatch):
    import json as _json
    from contentpilot.copilot import triage
    with service.transaction() as conn:
        ks.add_to_knowledge(conn, 1, [ks.list_topics(conn)[1]["id"]])
        ks.add_to_knowledge(conn, 2, [ks.list_topics(conn)[1]["id"]])
    at = run("pages/6_Knowledge.py")
    assert not at.exception
    labels_ = [b.label for b in at.button]
    assert {"Update now (cheap)", "Run batch (strong model)", "Export for Claude"} <= set(labels_)
    caps = " ".join(c.value for c in at.caption)
    assert "quick look" in caps and "good number of posts" in caps and "own Claude subscription" in caps
    assert "No update has been run yet" in caps
    assert any("estimated" in m.value for m in at.markdown)

    monkeypatch.setattr(triage, "openrouter_llm", lambda system, user: (_json.dumps({"verdict": "note", "bullets": ["A quick note"]}), {"cost": 0.0002}))
    next(b for b in at.button if b.label == "Update now (cheap)").click().run()
    assert not at.exception
    assert any("Quick notes added" in s.value for s in at.success)
    assert any("Last run: Update now (cheap)" in c.value for c in at.caption)
    with service.transaction() as conn:
        assert ks.get_item(conn, 1)["noted_in_rev"] == 1 and ks.get_item(conn, 1)["state"] == "pending"

    next(b for b in at.button if b.label == "Run batch (strong model)").click().run()
    assert not at.exception
    with service.transaction() as conn:
        from contentpilot.copilot import knowledge_update as ku
        assert ku.active_run(conn)["state"] == "queued"
    again = run("pages/6_Knowledge.py")
    assert next(b for b in again.button if b.label == "Run batch (strong model)").disabled      # one at a time


def test_knowledge_settings_save_and_done_log_lists_runs(seeded):
    at = run("pages/6_Knowledge.py")
    at.number_input(key="kn_set_cap").set_value(0.5)
    at.text_input(key="kn_set_model").set_value("vendor/model-x")
    at.checkbox(key="kn_set_cheap").uncheck()
    next(b for b in at.button if b.label == "Save settings").click().run()
    assert not at.exception and any("Settings saved" in s.value for s in at.success)
    from contentpilot.copilot import knowledge_update as ku
    with service.transaction() as conn:
        s = ku.get_settings(conn)
    assert (s["per_run_cap_usd"], s["strong_model"], s["quick_notes_cheap"]) == (0.5, "vendor/model-x", False)
    assert "not offered" in " ".join(c.value for c in at.caption)
    run("pages/3_Done_log.py")
