"""Sprint 7a-2: Triage mode, the Knowledge Read tab and the compact Jobs list. Streamlit AppTest, temp database, no model."""
import os
import time

import pytest

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest

from contentpilot import config, db
from contentpilot.copilot import fit, service
from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = 86_400


@pytest.fixture(autouse=True)
def _no_personal_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))


def run(page, query=None, at=None):
    if at is None:
        at = AppTest.from_file(os.path.join(ROOT, page), default_timeout=30)
        for k, v in (query or {}).items():
            at.query_params[k] = v
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def add_post(c, sid, kind, saved_days_ago, title=None, angle="React: share your own approach"):
    now = int(time.time())
    c.execute("INSERT OR IGNORE INTO authors (id, name) VALUES (?, ?)", (sid, f"Author {sid}"))
    c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
              "VALUES (?, 'linkedin', ?, ?, ?, 'Report this post\nBody text of the post.\n\n[Like](x)', ?, ?, ?)",
              (sid, f"https://li/{sid}", title or f"Post number {sid} about launch reviews", sid, now - 20 * DAY, now - saved_days_ago * DAY, now))
    c.execute("INSERT INTO post_state (source_id, post_type, status, summary, suggested_action, due_at, role_title) "
              "VALUES (?, ?, 'open', ?, ?, ?, ?)", (sid, kind, f"Summary {sid}", angle, now - DAY, "Senior TPM" if kind == "job" else None))
    if kind == "job":
        c.execute("INSERT INTO job_tracking (source_id, user_status) VALUES (?, 'not_started')", (sid,))


@pytest.fixture()
def seeded():
    c = db.get_connection()
    for sid, kind, age in ((1, "learning", 1), (2, "post_idea", 2), (3, "job", 40), (4, "tool", 3), (5, "learning", 50)):
        add_post(c, sid, kind, age)
    c.commit()
    ks.ensure_topics(c, int(time.time()))
    c.close()


def keys(at):
    return [b.key for b in at.button if b.key]


def snapshot():
    c = db.get_connection()
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("actions", "post_state", "knowledge_items")}, \
            [tuple(r) for r in c.execute("SELECT source_id, status FROM post_state ORDER BY source_id")]
    finally:
        c.close()


# --- Triage mode ---------------------------------------------------------------------------------------------------------

def test_triage_toggle_and_query_param_show_one_post_newest_saved_first(seeded):
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    assert at.toggle(key="triage_mode").value is True
    assert any("5 left · 0 done today" in m.value for m in at.markdown)
    assert [k for k in keys(at) if k.startswith("tri_") and k.endswith("_knowledge_add")] == ["tri_1_knowledge_add"]   # post 1: newest saved
    assert not any(k.startswith("1_") or k.startswith("2_") for k in keys(at))                                         # not the normal list
    text = " ".join(m.value for m in at.markdown)
    assert "Post number 1 about launch reviews" in text and "Post number 2" not in text and "Summary 1" in text
    assert "Author 1" in " ".join(c.value for c in at.caption)
    again = run("pages/1_Inbox.py")                                                                                    # no param: the normal Inbox
    assert again.toggle(key="triage_mode").value is False and "1_knowledge_add" in keys(again)
    again.toggle(key="triage_mode").set_value(True)
    flipped = run(None, at=again)
    assert any("5 left" in m.value for m in flipped.markdown)


def test_buttons_are_full_width_stacked_in_thumb_order_with_the_type_button_last(seeded):
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    labels = [b.label for b in at.button if b.key and b.key.startswith("tri_1_")]
    assert labels == ["Add to Knowledge", "Dismiss", "Mark read", "Later"]                                              # a plain learning post
    src = open(os.path.join(ROOT, "pages", "1_Inbox.py"), encoding="utf-8").read().split("if triage_on:")[1].split("# --- Add a link")[0]
    assert src.count("st.button(") >= 6 and src.count("st.button(") == src.count('width="stretch"')                  # every button is full width
    assert len(at.columns) <= 2                                                                                          # sort + saved-within only


def test_each_action_uses_the_existing_service_call_moves_to_the_next_post_and_counts_down(seeded):
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    at.button(key="tri_1_read").click()
    at = run(None, at=at)
    assert any("4 left · 1 done today" in m.value for m in at.markdown)
    assert "tri_2_knowledge_add" in keys(at)
    c = db.get_connection()
    assert c.execute("SELECT action FROM actions WHERE source_id = 1").fetchone()[0] == "read"
    assert c.execute("SELECT status FROM post_state WHERE source_id = 1").fetchone()[0] == "read"
    c.close()
    at.button(key="tri_2_dismiss").click()
    at = run(None, at=at)
    c = db.get_connection()
    assert c.execute("SELECT status FROM post_state WHERE source_id = 2").fetchone()[0] == "dismissed"
    c.close()
    assert any("3 left · 2 done today" in m.value for m in at.markdown)
    done = run("pages/3_Done_log.py")                                                                                   # the Done log shows both
    assert "Post number 1 about launch reviews" in " ".join(m.value for m in done.markdown)


def test_add_to_knowledge_in_triage_uses_add_to_knowledge_with_the_edited_topics(seeded):
    c = db.get_connection()
    topics = ks.list_topics(c, include_unsorted=False)
    c.close()
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    at.multiselect(key="ktopics_1").set_value([topics[0]["name"], topics[2]["name"]])
    at.button(key="tri_1_knowledge_add").click()
    at = run(None, at=at)
    c = db.get_connection()
    item = ks.get_item(c, 1)
    assert [t["name"] for t in item["topics"]] == [topics[0]["name"], topics[2]["name"]] and item["state"] == "pending"
    assert c.execute("SELECT COUNT(*) FROM actions WHERE source_id = 1 AND action = 'knowledge_add'").fetchone()[0] == 1
    c.close()
    assert any("4 left" in m.value for m in at.markdown)


def test_suggest_topics_button_fills_the_chips_from_the_tagger(seeded, monkeypatch):
    c = db.get_connection()
    topics = ks.list_topics(c, include_unsorted=False)
    c.close()
    monkeypatch.setattr(ks, "propose_topics", lambda conn, sid, *a, **k: ([topics[1]["id"]], {}))
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    at.button(key="tri_suggest_1").click()
    at = run(None, at=at)
    assert at.multiselect(key="ktopics_1").value == [topics[1]["name"]]


def test_later_skips_for_this_session_and_writes_nothing(seeded):
    before = snapshot()
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    at.button(key="tri_1_later").click()
    at = run(None, at=at)
    assert any("4 left · 0 done today" in m.value and "1 skipped for now" in m.value for m in at.markdown)
    assert "tri_2_knowledge_add" in keys(at)
    assert snapshot() == before                                                                                          # nothing in the database changed
    at.button(key="tri_2_later").click()
    at = run(None, at=at)
    assert any("3 left" in m.value and "2 skipped" in m.value for m in at.markdown)
    assert snapshot() == before
    fresh = run("pages/1_Inbox.py", {"mode": "triage"})                                                                  # a new session sees post 1 again
    assert "tri_1_knowledge_add" in keys(fresh)


def test_type_specific_buttons_and_open_postpilot_on_ideas(seeded):
    c = db.get_connection()
    c.execute("UPDATE post_state SET status = 'read' WHERE source_id IN (1, 5)")
    c.commit()
    c.close()
    at = run("pages/1_Inbox.py", {"mode": "triage"})                                                                     # post 2 is the newest open one: an idea
    assert [b.label for b in at.button if b.key and b.key.startswith("tri_2_")] == ["Add to Knowledge", "Dismiss", "Mark read", "Later", "Send to PostPilot"]
    assert any("PostPilot" in e.proto.label for e in at.get("link_button"))                                              # before sending
    at.button(key="tri_2_send_postpilot").click()
    at = run(None, at=at)
    assert any("Sent to PostPilot" in s.value for s in at.success)
    assert any("PostPilot" in e.proto.label for e in at.get("link_button"))                                              # and after
    c = db.get_connection()
    assert service.has_action(c, 2, "send_postpilot")
    c.execute("UPDATE post_state SET status = 'read' WHERE source_id = 2")
    c.commit()
    c.close()
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    assert "tri_3_shortlist" in keys(at) or "tri_4_park" in keys(at)


def test_job_and_tool_get_shortlist_and_park(seeded):
    c = db.get_connection()
    c.execute("UPDATE post_state SET status = 'read' WHERE source_id IN (1, 2, 5)")
    c.commit()
    c.close()
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    assert "tri_4_park" in keys(at)                                                                                      # newest saved: the tool
    at.button(key="tri_4_park").click()
    at = run(None, at=at)
    assert "tri_3_shortlist" in keys(at)
    c = db.get_connection()
    assert c.execute("SELECT action FROM actions WHERE source_id = 4").fetchone()[0] == "park"
    c.close()


def test_triage_respects_saved_within_and_says_when_it_is_empty(seeded):
    at = run("pages/1_Inbox.py", {"mode": "triage"})
    at.selectbox(key="list_within_w").select(7)
    at = run(None, at=at)
    assert any("3 left" in m.value for m in at.markdown)                                                                 # posts 3 and 5 are older than 7 days
    c = db.get_connection()
    c.execute("UPDATE post_state SET status = 'read'")
    c.commit()
    c.close()
    at = run(None, at=at)
    assert any("Nothing left to triage" in s.value for s in at.success)


# --- Knowledge Read tab ------------------------------------------------------------------------------------------------

@pytest.fixture()
def with_doc(seeded):
    c = db.get_connection()
    topics = ks.list_topics(c, include_unsorted=False)
    doc = kn.new_doc(ks.section_topics(c), rev=3)
    a, b = doc.sections[topics[0]["id"]], doc.sections[topics[1]["id"]]
    a.parts["For a TPM"] = [kn.Bullet("Name one owner per risk", "2026-11-20", [1, 2])]
    a.parts["Interview angle"] = [kn.Bullet("How do you run a review? Skeleton: owners, risks", "2026-11-20", [1])]
    a.parts["Established"] = [kn.Bullet("Reviews find risks early", "2026-11-19", [1, 2])]
    a.parts["Contested"] = [kn.Bullet("Some prefer ranges", "2026-11-18", [1])]
    a.parts["Time-sensitive"] = [kn.Bullet("Tool X costs $5 a month", "2026-01-02", [2])]
    b.parts["Established"] = [kn.Bullet("Roadmaps are bets", "2026-11-10", [5])]
    ks._store_doc(c, doc, int(time.time()))
    c.commit()
    c.close()
    return topics


def test_read_tab_is_first_shows_one_topic_with_the_right_parts_open_and_links_to_posts(with_doc):
    topics = with_doc
    at = run("pages/6_Knowledge.py")
    assert at.tabs[0].label == "Read"
    exp = {e.label: e for e in at.expander}
    assert exp["For a TPM (1)"].proto.expanded and exp["Interview angle (1)"].proto.expanded
    for closed in ("Established (1)", "Contested (1)", "Time-sensitive (1)"):
        assert not exp[closed].proto.expanded
    assert at.selectbox(key="kn_read_topic").value == topics[0]["id"]                                                    # first topic with content
    text = " ".join(m.value for m in at.tabs[0].markdown)
    assert "[P1](https://li/1)" in text and "[P2](https://li/2)" in text                                                   # tappable links to the posts
    assert "May be outdated" in text and "2026-01-02" in text and "single source" in text                                  # tags and source dates stay
    assert "Roadmaps are bets" not in text                                                                                 # one topic at a time
    assert "Tool X costs \\$5" in text                                                                                      # a dollar sign cannot start LaTeX


def test_read_tab_opens_the_topic_from_the_email_link_and_switching_shows_the_other_topic(with_doc):
    topics = with_doc
    at = run("pages/6_Knowledge.py", {"topic": str(topics[1]["id"])})
    assert at.selectbox(key="kn_read_topic").value == topics[1]["id"]
    assert any("Roadmaps are bets" in m.value for m in at.tabs[0].markdown)
    at.selectbox(key="kn_read_topic").select(topics[0]["id"])
    at = run(None, at=at)
    assert any("Reviews find risks early" in m.value for m in at.tabs[0].markdown)


def test_read_tab_keyword_search_filters_bullets_across_topics(with_doc):
    at = run("pages/6_Knowledge.py")
    at.text_input(key="kn_read_q").set_value("roadmap")
    at = run(None, at=at)
    text = " ".join(m.value for m in at.tabs[0].markdown) + " ".join(c.value for c in at.tabs[0].caption)
    assert "1 point(s) match 'roadmap'" in text and "Roadmaps are bets" in text and "Name one owner" not in text
    at.text_input(key="kn_read_q").set_value("risk")
    at = run(None, at=at)
    text = " ".join(m.value for m in at.tabs[0].markdown)
    assert "Name one owner per risk" in text and "Reviews find risks early" in text and "Roadmaps are bets" not in text
    at.text_input(key="kn_read_q").set_value("zzzz")
    at = run(None, at=at)
    assert any("0 point(s) match" in c.value for c in at.tabs[0].caption)


def test_read_tab_has_no_table_and_no_wide_layout(with_doc):
    at = run("pages/6_Knowledge.py")
    read = at.tabs[0]
    assert not read.get("dataframe") and not read.get("table")                                                            # no wide tables in the Read tab
    assert not [c for c in read.get("column")]                                                                             # and no side-by-side columns
    page = open(os.path.join(ROOT, "pages", "6_Knowledge.py"), encoding="utf-8").read()
    read_src = page.split("with tab_read:")[1].split("# --- (a)")[0]
    assert "st.dataframe" not in read_src and "st.table" not in read_src and "st.columns" not in read_src
    assert 'layout="wide"' not in page and "layout='wide'" not in page                                                      # the page stays centered


def test_empty_document_says_so(seeded):
    at = run("pages/6_Knowledge.py")
    assert any("The document is empty" in i.value for i in at.info)


# --- Jobs on a phone -----------------------------------------------------------------------------------------------------

def test_jobs_top_is_a_compact_ranked_list_without_a_dataframe(seeded):
    c = db.get_connection()
    add_post(c, 6, "job", 2, title="Another job")
    c.execute("UPDATE post_state SET status = 'open' WHERE source_id = 3")
    service._store_output(c, fit.KIND, fit.cache_key(3, "h"), fit.PROMPT_VERSION,
                          {"fit_score": 91, "reasons": ["Strong fit: you ran launches", "second reason"], "employer": "Acme", "concern": "Onsite only"},
                          None, None, int(time.time()))
    c.commit()
    c.close()

    class R:
        ok, hash, notice, source = True, "h", "", "resume.md"
        text = "resume"
    at = AppTest.from_file(os.path.join(ROOT, "pages/4_Jobs.py"), default_timeout=30)
    import contentpilot.copilot.service as svc
    orig = svc.load_resume
    svc.load_resume = lambda *a, **k: R()
    try:
        at.run()
    finally:
        svc.load_resume = orig
    assert not at.exception, [e.value for e in at.exception]
    assert not at.get("dataframe")
    labels = [e.label for e in at.expander]
    first = next(l for l in labels if "Senior TPM" in l and "Acme" in l)
    assert first.startswith("Fit rank 1 ·") and "Not started" in first
    assert any("Strong fit: you ran launches" in m.value for m in at.markdown)
    apply_links = [e for e in at.get("link_button") if e.proto.label.startswith("Apply")]
    assert len(apply_links) >= 2 and all(e.proto.url.startswith("https://li/") for e in apply_links)
    page = open(os.path.join(ROOT, "pages", "4_Jobs.py"), encoding="utf-8").read()
    assert "st.dataframe" not in page                                                                                       # the fit scoring and Apply pack code are untouched


# --- blocked links: "Needs text" ---------------------------------------------------------------------------------------

def make_blocked(title="Login wall post"):
    c = db.get_connection()
    sid = service.save_blocked_stub(c, "https://www.linkedin.com/posts/walled-1", title)
    c.commit()
    c.close()
    return sid


def test_blocked_stub_is_listed_in_inbox_and_triage_and_leaves_after_pasting(seeded, monkeypatch):
    sid = make_blocked()
    for query in (None, {"mode": "triage"}):
        at = run("pages/1_Inbox.py", query)
        assert any("Needs text (1)" in m.value for m in at.markdown)
        assert any(e.proto.label == "Paste the text" and e.proto.url == f"/share/paste?id={sid}" for e in at.get("link_button"))
    c = db.get_connection()
    assert service.home_counts(c)["needs_text"] == 1
    from contentpilot.copilot import triage
    llm = lambda s, u: ('{"items": [{"id": %d, "post_type": "learning", "summary": "s", "suggested_action": "a", "topics": ["t"]}]}' % sid, {"cost": 0.0})
    service.save_pasted_text(c, sid, "We run launch reviews every week with named owners.", llm=llm)
    c.commit()
    assert service.list_needs_text(c) == []
    c.close()
    assert not any("Needs text" in m.value for m in run("pages/1_Inbox.py").markdown)


def test_dismissing_a_blocked_link_removes_it_and_is_logged(seeded):
    sid = make_blocked()
    at = run("pages/1_Inbox.py")
    at.button(key=f"nt_dismiss_{sid}").click()
    at = run(None, at=at)
    assert not any("Needs text" in m.value for m in at.markdown)
    c = db.get_connection()
    assert c.execute("SELECT action FROM actions WHERE source_id = ?", (sid,)).fetchone()[0] == "dismiss"
    c.close()


def test_home_shows_the_count_only_when_positive(seeded):
    assert not any("need their text" in i.value for i in run("Home.py").info)
    make_blocked()
    assert any("1 saved link(s) need their text" in i.value for i in run("Home.py").info)


def test_digest_nudge_only_when_needs_text_is_positive(seeded):
    from contentpilot.copilot import digest
    c = db.get_connection()
    now = int(time.time())
    d = digest.build_daily(c, now, "https://app.example.ts.net")
    assert "need their text" not in (d.text if d else "")
    make_blocked()
    d = digest.build_daily(c, now, "https://app.example.ts.net")
    assert "1 saved link needs their text pasted" in d.text and d.counts["needs_text"] == 1 and "1 need text" in d.subject
    c.close()
