"""Per-path post text cap: 3,000 characters on API paths, EXPORT_POST_CHARS (default 8,000) for Export for Claude."""
import pytest

from contentpilot import config
from contentpilot.copilot import knowledge as k
from contentpilot.copilot import knowledge_service as ks

NOW = 1_800_000_000
PARAS = "\n\n".join(f"Paragraph {i:02d}. " + "word " * 18 for i in range(100))      # ~10,000 characters, 100 paragraphs


def post_body(out: str) -> str:
    return out.split("<post ", 1)[1].split(">", 1)[1].split("</post>")[0].strip()


def test_export_cap_is_8000_by_default_3000_for_api_paths_and_the_marker_shows_the_cap():
    assert k.POST_CHAR_CAP == 3000 and k.EXPORT_POST_CHARS == 8000
    p = [k.ExportPost(1, "A", "2026-01-01", "https://x/1", [2], PARAS)]
    args = ("EX-0001", 0, [], [(2, "A")], p, {2: "A"})
    export = post_body(k.build_export(*args))                       # Export for Claude: 8,000
    assert 7000 < len(export) <= 8000 and export.endswith("[text cut at 8,000 characters]")
    api = k.clean_post_text(PARAS)                                    # API paths: 3,000
    assert 2500 < len(api) <= 3000 and api.endswith("[text cut at 3,000 characters]")
    small = post_body(k.build_export(*args, cap=1200))
    assert len(small) <= 1200 and small.endswith("[text cut at 1,200 characters]")
    tiny = [k.ExportPost(1, "A", "d", "u", [2], "tiny")]
    assert post_body(k.build_export("EX-0001", 0, [], [(2, "A")], tiny, {2: "A"})) == "tiny"    # under the cap: no marker


def test_cut_happens_at_a_paragraph_boundary():
    out = k.clean_post_text(PARAS, 3000)
    kept = out.rsplit(" [text cut", 1)[0]
    assert kept.endswith("word") and "\n\n" in kept                                # a whole paragraph, not mid-word
    last = kept.split("\n\n")[-1]
    assert last.startswith("Paragraph ") and last.count("word") == 18
    one = k.clean_post_text("Sentence one is here. " * 300, 500)                  # no paragraphs: falls back to a sentence end
    assert one.rsplit(" [text cut", 1)[0].endswith("here.")
    assert len(k.clean_post_text("x" * 5000, 600)) <= 600                         # no boundary at all: hard cut, still capped


@pytest.fixture()
def conn():
    from contentpilot import db
    c = db.get_connection()
    c.execute("INSERT INTO authors (id, name) VALUES (1, 'A')")
    long_body = "\n\n".join(f"Paragraph {i}. " + "text " * 30 for i in range(60))
    c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
              "VALUES (1, 'linkedin', 'https://li/1', 'A long enough title here', 1, ?, ?, ?, ?)",
              ("Title: t\n\nMarkdown Content:\n" + long_body, NOW, NOW, NOW))
    c.execute("INSERT INTO post_state (source_id, post_type, status, summary, due_at) VALUES (1, 'learning', 'open', 's', ?)", (NOW,))
    c.commit()
    ks.ensure_topics(c, NOW)
    c.commit()
    yield c
    c.close()


def test_export_post_chars_setting_changes_the_cap_and_a_bad_value_falls_back(conn, monkeypatch):
    topic = ks.list_topics(conn, include_unsorted=False)[0]["id"]
    ks.add_to_knowledge(conn, 1, [topic], now=NOW)
    for value, cap in (("2500", 2500), ("not a number", 8000), ("10", 500)):
        monkeypatch.setenv("EXPORT_POST_CHARS", value)
        body = post_body(ks.create_export(conn, NOW)["text"])
        assert len(body) <= cap, (value, len(body))
        assert f"[text cut at {cap:,} characters]" in body or cap == 8000        # the 60 paragraphs (~10k) exceed 2,500 and 500
    monkeypatch.delenv("EXPORT_POST_CHARS")
    assert config.export_post_chars() == 8000


def test_export_instructions_prompt_wording_rules_1_2_and_6():
    t = " ".join(k.INSTRUCTIONS.split())
    for phrase in (
        "exclude it with a reason instead. Do not keep a post and add a caveat in its place. A post marked forced=true is the only exception.",
        "If a post is now forced=true and the section still holds an old excluded note for it, delete that note and include the post.",
        "Describe a post's motive only as far as the post shows it. Say 'promotes a vendor platform', not 'sponsored', unless the post says so.",
        "Cite a post only for what that post actually says. Do not combine two posts to create a conclusion and tag it as two sources.",
        "start the bullet with 'Inference:' and cite each post it draws on.",
    ):
        assert phrase in t, phrase
    out = k.build_export("EX-0001", 0, [], [(2, "A")], [], {2: "A"})
    assert "promotes a vendor platform" in out and "start the bullet with 'Inference:'" in out
