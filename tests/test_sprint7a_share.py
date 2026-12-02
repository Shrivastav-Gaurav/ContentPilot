"""Sprint 7a-1: the phone share flow. Fake fetcher and fake model (see test_api.calls); no network."""
import re

import pytest

from test_api import HOST, TOKEN, calls, client  # noqa: F401  (fixtures)

from contentpilot import db
from contentpilot.copilot import knowledge_service as ks

HDR = {"Origin": f"https://{HOST}", "Tailscale-User-Login": "me@example.com"}
LEARN = "https://www.linkedin.com/posts/learn-77"
BLOCKED = "https://www.linkedin.com/posts/blocked-77"


def share(client, url=LEARN, **extra):
    return client.post("/share", data={"url": url, **extra}, headers=HDR)


def one(sql, *params):
    c = db.get_connection()
    try:
        return c.execute(sql, params).fetchone()
    finally:
        c.close()


def test_a_shared_post_lands_once_and_the_confirmation_has_the_three_buttons(client, calls):
    r = share(client)
    assert r.status_code == 200 and "Added to Inbox" in r.text
    assert "We are hiring" not in r.text and "How we run launch reviews" in r.text                 # the post title
    assert "Add to Knowledge now" in r.text and "Open in ContentPilot" in r.text and "Share another" in r.text
    assert one("SELECT COUNT(*) FROM sources")[0] == 1
    sid = one("SELECT id FROM sources")[0]
    assert f"href='/Inbox?post={sid}'" in r.text and "href='/share'" in r.text


def test_sharing_the_same_url_twice_says_already_saved_and_never_duplicates(client, calls):
    share(client)
    r = share(client)
    assert "Already saved" in r.text and "Open in ContentPilot" in r.text
    assert one("SELECT COUNT(*) FROM sources")[0] == 1
    r = share(client, url=LEARN + "?utm_source=share&trk=abc")                                      # tracking junk does not make a new post
    assert "Already saved" in r.text and one("SELECT COUNT(*) FROM sources")[0] == 1


def test_add_to_knowledge_now_suggests_topics_as_chips_and_confirms_through_add_to_knowledge(client, calls, monkeypatch):
    share(client)
    sid = one("SELECT id FROM sources")[0]
    c = db.get_connection()
    topics = ks.list_topics(c, include_unsorted=False)
    c.commit()
    c.close()
    seen = {}
    real_add = ks.add_to_knowledge

    def spy(conn, source_id, topic_ids=None, *a, **k):
        seen["call"] = (source_id, list(topic_ids or []))
        return real_add(conn, source_id, topic_ids, *a, **k)

    monkeypatch.setattr(ks, "propose_topics", lambda conn, source_id, *a, **k: ([topics[1]["id"]], {"llm_calls": 1}))
    monkeypatch.setattr(ks, "add_to_knowledge", spy)

    page = client.post("/share/knowledge", data={"id": sid, "step": "suggest"}, headers=HDR)
    assert page.status_code == 200 and page.text.count("type='checkbox'") == len(topics)
    ticked = re.findall(r"name='topic' value='(\d+)' checked", page.text)
    assert ticked == [str(topics[1]["id"])]                                                          # only the suggestion is ticked
    assert "Add to Knowledge</button>" in page.text and "min-height:48px" in page.text

    done = client.post("/share/knowledge", data={"id": sid, "step": "confirm", "topic": [str(topics[1]["id"]), str(topics[2]["id"])]}, headers=HDR)
    assert "Added to Knowledge" in done.text and topics[1]["name"] in done.text
    assert seen["call"] == (sid, [topics[1]["id"], topics[2]["id"]])                                # the same service call as the Inbox
    c = db.get_connection()
    assert [t["name"] for t in ks.get_item(c, sid)["topics"]] == [topics[1]["name"], topics[2]["name"]]
    assert c.execute("SELECT COUNT(*) FROM actions WHERE source_id = ? AND action = 'knowledge_add'", (sid,)).fetchone()[0] == 1
    c.close()
    again = client.post("/share/knowledge", data={"id": sid, "step": "suggest"}, headers=HDR)          # shared again later
    assert "Already saved" in again.text and "Already in Knowledge" in again.text


def test_confirming_with_nothing_ticked_files_it_as_unsorted_with_a_note(client, calls, monkeypatch):
    share(client)
    sid = one("SELECT id FROM sources")[0]
    monkeypatch.setattr(ks, "propose_topics", lambda *a, **k: ([], {}))
    suggest = client.post("/share/knowledge", data={"id": sid, "step": "suggest"}, headers=HDR)
    assert "Not sure where it belongs" in suggest.text and " checked" not in suggest.text
    done = client.post("/share/knowledge", data={"id": sid, "step": "confirm"}, headers=HDR)
    assert "Added to Knowledge" in done.text and "Unsorted" in done.text
    assert one("SELECT topic_id FROM knowledge_item_topics WHERE source_id = ?", sid)[0] == ks.UNSORTED_ID


def test_a_failing_tagger_still_lets_you_pick_topics_yourself(client, calls, monkeypatch):
    share(client)
    sid = one("SELECT id FROM sources")[0]

    def boom(*a, **k):
        raise RuntimeError("model down")
    monkeypatch.setattr(ks, "propose_topics", boom)
    page = client.post("/share/knowledge", data={"id": sid, "step": "suggest"}, headers=HDR)
    assert page.status_code == 200 and "Topic suggestion failed" in page.text and "type='checkbox'" in page.text


def test_a_blocked_post_is_saved_with_status_blocked_and_offers_paste_the_text(client, calls):
    r = share(client, url=BLOCKED, title="A post behind a login")
    assert "could not read that post" in r.text and "Paste the text" in r.text and "Add to Knowledge now" not in r.text
    row = one("SELECT id, fetch_status, raw_text, title FROM sources")
    assert row["fetch_status"] == "blocked" and row["raw_text"] == "" and row["title"] == "A post behind a login"
    assert f"href='/share/paste?id={row['id']}'" in r.text
    assert one("SELECT COUNT(*) FROM post_state")[0] == 0                                            # no text: not sorted, not in the Inbox
    share(client, url=BLOCKED)                                                                         # again: still one row
    assert one("SELECT COUNT(*) FROM sources")[0] == 1
    assert calls["llm"] == 0


def test_pasting_the_text_sorts_the_post_into_the_inbox(client, calls):
    share(client, url=BLOCKED, title="A post behind a login")
    sid = one("SELECT id FROM sources")[0]
    form = client.get(f"/share/paste?id={sid}")
    assert form.status_code == 200 and "<textarea" in form.text and "Save and sort" in form.text and "A post behind a login" in form.text
    r = client.post("/share/paste", data={"id": sid, "text": "We run launch reviews every week.\nOwners name their risks."}, headers=HDR)
    assert "Added to Inbox" in r.text and "Add to Knowledge now" in r.text
    row = one("SELECT fetch_status, raw_text FROM sources WHERE id = ?", sid)
    assert row["fetch_status"] == "manual" and "launch reviews" in row["raw_text"]
    assert one("SELECT status, post_type FROM post_state WHERE source_id = ?", sid)["status"] == "open"
    assert "Already saved" in share(client, url=BLOCKED).text


def test_pasting_too_little_changes_nothing_and_says_why(client, calls):
    share(client, url=BLOCKED)
    sid = one("SELECT id FROM sources")[0]
    r = client.post("/share/paste", data={"id": sid, "text": "short"}, headers=HDR)
    assert "at least 20 characters" in r.text and "<textarea" in r.text
    assert one("SELECT fetch_status, raw_text FROM sources")["fetch_status"] == "blocked"
    assert client.get("/share/paste?id=999").status_code == 404


def test_the_new_share_routes_keep_the_tailnet_identity_check(client, calls):
    share(client)
    sid = one("SELECT id FROM sources")[0]
    for path, data in (("/share/knowledge", {"id": sid, "step": "suggest"}), ("/share/paste", {"id": sid, "text": "x" * 30})):
        assert client.post(path, data=data).status_code == 403                                      # no Origin
        assert client.post(path, data=data, headers={"Origin": "https://evil.example", "Tailscale-User-Login": "me@x"}).status_code == 403
        assert client.post(path, data=data, headers={"Origin": f"https://{HOST}"}).status_code == 403   # not through the tailnet
    assert client.post("/share/knowledge", data={"id": sid, "step": "suggest"}, headers={"X-Ingest-Token": TOKEN}).status_code in (200,)


def test_pages_are_light_and_touch_friendly(client, calls):
    r = share(client)
    html = r.text
    assert 'name="viewport" content="width=device-width,initial-scale=1' in html
    assert "<script src" not in html and "https://cdn" not in html                                    # no framework, no external file
    sizes = [int(m) for m in re.findall(r"min-height:(\d+)px", html)]
    assert sizes and min(sizes) >= 44
    assert len(html) < 20_000
    landing = client.get("/share").text
    assert "Install app" in landing and "type='url'" in landing


def test_health_lists_the_share_target_without_weakening_anything(client):
    body = client.get("/api/health").json()
    assert body["share_target"] is True
    assert client.get("/manifest.json").json()["share_target"]["action"] == "/share"
