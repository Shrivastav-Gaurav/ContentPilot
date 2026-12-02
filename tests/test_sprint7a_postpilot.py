"""Sprint 7a-5: the Open PostPilot link and button. No network."""
import json
import os
import time
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest

from contentpilot import config, db
from contentpilot.copilot import service
from scripts import v3_postpilot_link_check as chk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def conn():
    c = db.get_connection()
    chk._seed(c)
    yield c
    c.close()


def test_default_url_is_the_tailnet_address_and_the_env_overrides_it(monkeypatch):
    monkeypatch.delenv("POSTPILOT_UI_URL", raising=False)
    assert config.postpilot_ui_url() == "http://100.78.225.111:4000"
    monkeypatch.setenv("POSTPILOT_UI_URL", "https://pp.example.ts.net/")
    assert config.postpilot_ui_url() == "https://pp.example.ts.net"


def test_link_shape_matches_what_postpilot_reads(conn):
    url, cut = service.postpilot_link(conn, 3)
    parts = urlsplit(url)
    assert url.startswith(config.postpilot_ui_url() + "/?tab=approvals&idea=")
    idea = parse_qs(parts.query)["idea"][0]
    assert len(idea) <= service.POSTPILOT_IDEA_MAX and "Angle: share what you do differently" in idea
    assert parts.fragment.startswith("src=")                                 # the post text rides in the fragment
    src = json.loads(unquote(parts.fragment[4:]))
    assert set(src) == {"name", "url", "text"} and src["url"].endswith("sample-3")
    assert len(src["text"]) <= service.POSTPILOT_SOURCE_TEXT_MAX
    assert "src=" not in parts.query                                         # never in the part a server sees


def test_caps_are_applied_to_idea_and_source_text(conn):
    info = service.postpilot_link_info(conn, 3)
    assert info["idea_chars"] <= service.POSTPILOT_IDEA_MAX and info["source_chars"] == service.POSTPILOT_SOURCE_TEXT_MAX
    assert info["has_source_text"] and info["has_source_url"] and info["shortened"] is False
    conn.execute("UPDATE sources SET title = ? WHERE id = 1", ("x" * 900,))
    info = service.postpilot_link_info(conn, 1)
    assert info["idea_chars"] == service.POSTPILOT_IDEA_MAX and info["shortened"] and "&cut=1" in info["url"]


def test_a_post_without_a_captured_body_still_links_with_the_idea_only(conn):
    conn.execute("UPDATE sources SET raw_text = 'no body markers' WHERE id = 2")
    info = service.postpilot_link_info(conn, 2)
    assert not info["has_source_text"] and "#src=" not in info["url"] and "idea=" in info["url"]


def test_link_over_8000_characters_is_flagged(conn):
    conn.execute("UPDATE sources SET raw_text = ? WHERE id = 3", ("Report this post\n" + ("é\n" * 1500) + "\n\n[Like](x)",))
    assert service.postpilot_link_info(conn, 3)["too_long"] is True


def test_check_script_prints_three_links_and_passes(capsys):
    assert chk.main([]) == 0
    out = capsys.readouterr().out
    assert out.count("source URL yes") == 3 and "All links are within the limit" in out


def seed_idea(post_type="post_idea", status="open"):
    now = int(time.time())
    c = db.get_connection()
    c.execute("INSERT INTO authors (id, name) VALUES (1, 'Priya')")
    c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, saved_at, fetched_at) "
              "VALUES (1, 'linkedin', 'https://li/1', 'Why reviews matter', 1, 'Report this post\nBody here.\n\n[Like](x)', ?, ?)", (now, now))
    c.execute("INSERT INTO post_state (source_id, post_type, status, summary, suggested_action) VALUES (1, ?, ?, 'sum', 'React: x')", (post_type, status))
    c.commit()
    c.close()


def link_buttons(at):
    return [e for e in at.get("link_button") if "PostPilot" in e.proto.label]


def run(page):
    at = AppTest.from_file(os.path.join(ROOT, page), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_open_postpilot_is_on_the_inbox_idea_before_sending_and_not_on_other_types():
    seed_idea()
    assert len(link_buttons(run("pages/1_Inbox.py"))) == 1
    db.get_connection().execute("UPDATE post_state SET post_type = 'learning'").connection.commit()
    assert link_buttons(run("pages/1_Inbox.py")) == []


def test_open_postpilot_is_in_the_done_log_for_a_sent_post_and_in_search():
    seed_idea()
    with service.transaction() as c:
        service.send_to_postpilot(c, 1)
    assert len(link_buttons(run("pages/3_Done_log.py"))) == 1
    assert len(link_buttons(run("pages/2_Search.py"))) == 1
