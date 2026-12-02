"""Optional 'verified <date>' on a bullet's tag: parser, freshness, display, export instructions, import checks."""
from datetime import date

import pytest

from contentpilot.copilot import knowledge as k
from contentpilot.copilot import knowledge_service as ks

NOW = 1_800_000_000          # 2027-01-15
HEAD = "<!-- cp-doc rev=1 export=none -->\n"
SECTION = ("<!-- section:2 -->\n## Tools\n### Established\n### Contested\n### Time-sensitive\n{ts}\n"
           "### For a TPM\n### Interview angle\n### New, not yet reviewed\n")


def doc_text(ts_line: str, est_line: str = "") -> str:
    body = SECTION.format(ts=ts_line)
    return HEAD + body.replace("### Established\n", "### Established\n" + (est_line + "\n" if est_line else ""))


OLD = "- Model Alpha costs $0.50 (single source, 2024-12-19) [P110]"
NEW = "- Model Alpha costs $0.50 (single source, 2024-12-19, verified 2026-12-02) [P110]"
MULTI = "- Both agree (2 sources, 2026-01-05, verified 2026-12-01) [P1][P2]"


def test_old_format_bullets_still_parse_and_round_trip():
    d = k.parse(doc_text(OLD))
    b = d.sections[2].parts["Time-sensitive"][0]
    assert (b.date, b.verified, b.ids) == ("2024-12-19", None, [110])
    assert b.line() == OLD and k.parse(d.render()).render() == d.render()


def test_verified_bullets_parse_and_round_trip_for_single_and_multiple_sources():
    d = k.parse(doc_text(NEW, MULTI))
    ts = d.sections[2].parts["Time-sensitive"][0]
    est = d.sections[2].parts["Established"][0]
    assert (ts.date, ts.verified) == ("2024-12-19", "2026-12-02")
    assert (est.date, est.verified, est.ids) == ("2026-01-05", "2026-12-01", [1, 2])
    assert ts.line() == NEW and est.line() == MULTI
    assert k.parse(d.render()).render() == d.render()


@pytest.mark.parametrize("bad, fragment", [
    ("- x (single source, 2024-12-19, verified 2026-13-45) [P1]", "not a date"),
    ("- x (single source, 2024-12-19, verified) [P1]", "a bullet must end"),
    ("- x (single source, 2024-12-19, checked 2026-12-02) [P1]", "a bullet must end"),
    ("- x (2 sources, 2024-12-19, verified 2026-12-02) [P1]", "cites 1 post"),
])
def test_malformed_verified_tags_are_rejected(bad, fragment):
    with pytest.raises(k.FormatError) as e:
        k.parse(doc_text(bad))
    assert any(fragment in m for m in e.value.errors), e.value.errors


def test_a_verified_date_in_the_future_is_rejected():
    text = doc_text("- x (single source, 2024-12-19, verified 2026-12-03) [P1]")
    assert k.parse(text, today=date(2026, 12, 3)).sections[2].parts["Time-sensitive"][0].verified == "2026-12-03"   # today is fine
    with pytest.raises(k.FormatError) as e:
        k.parse(text, today=date(2026, 12, 2))
    assert "verified 2026-12-03 is in the future (today is 2026-12-02)" in e.value.errors[0]
    k.parse(text)                                                       # no `today` given (stored documents): not re-checked


def test_may_be_outdated_uses_the_later_of_source_and_verified_date():
    old = k.Bullet("Alpha costs $0.50", "2024-12-19", [110])
    checked = k.Bullet("Alpha costs $0.50", "2024-12-19", [110], verified="2026-12-02")
    today = date(2026, 12, 20)
    assert k.is_outdated(old, "Time-sensitive", today)                              # source is two years old
    assert not k.is_outdated(checked, "Time-sensitive", today)                      # but it was checked 18 days ago
    assert k.is_outdated(checked, "Time-sensitive", date(2027, 4, 1))               # and goes stale again 90 days after the check
    assert checked.newest() == "2026-12-02" and old.newest() == "2024-12-19"
    stale_check = k.Bullet("x", "2026-11-30", [1], verified="2026-01-01")           # a check older than the source: source wins
    assert stale_check.newest() == "2026-11-30"
    assert not k.is_outdated(checked, "Established", date(2030, 1, 1))              # only time-sensitive points carry the flag


def test_the_page_text_shows_verified_next_to_the_tag():
    sec = k.parse(doc_text(NEW)).sections[2]
    md = k.section_markdown(sec, date(2026, 12, 20), {110: "https://x/110"})
    assert "single source, 2024-12-19, verified 2026-12-02 [P110](https://x/110)" in md
    assert "May be outdated" not in md
    sec.parts["Time-sensitive"][0].verified = None
    again = k.section_markdown(sec, date(2026, 12, 20))
    assert "verified" not in again and "May be outdated" in again


def test_export_instructions_and_header_carry_the_verified_rule_and_todays_date():
    t = k.INSTRUCTIONS
    assert "add `, verified <today's date>`" in t and "leave the source date exactly as it was" in t
    assert "(single source, 2024-12-19, verified 2026-12-02) [P110]" in t
    assert "Do not add `verified` to a claim you did not check" in t
    out = k.build_export("EX-0001", 0, [], [(2, "A")], [], {2: "A"}, today=date(2026, 12, 2))
    assert "# Today's date (use it for `verified`)\n\n2026-12-02\n" in out


# --- import checks ---------------------------------------------------------------------------------------

@pytest.fixture()
def conn():
    from contentpilot import db
    c = db.get_connection()
    c.execute("INSERT INTO authors (id, name) VALUES (1, 'A')")
    c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
              "VALUES (110, 'linkedin', 'https://li/110', 'A tool pricing post here', 1, 'Markdown Content:\nBody', ?, ?, ?)",
              (NOW, NOW, NOW))
    c.execute("INSERT INTO post_state (source_id, post_type, status, summary, due_at) VALUES (110, 'tool', 'open', 's', ?)", (NOW,))
    c.commit()
    ks.ensure_topics(c, NOW)
    c.commit()
    yield c
    c.close()


def returned(conn, ts_line: str):
    topic = ks.list_topics(conn, include_unsorted=False)[0]["id"]
    ks.add_to_knowledge(conn, 110, [topic], now=NOW)
    ex = ks.create_export(conn, NOW)
    name = dict(ks.section_topics(conn))[topic]
    text = (f"<!-- cp-doc rev=0 export={ex['export_id']} -->\n<!-- section:{topic} -->\n## {name}\n### Established\n"
            f"### Contested\n### Time-sensitive\n{ts_line}\n### For a TPM\n### Interview angle\n### New, not yet reviewed\n")
    return text, topic


def test_import_accepts_a_verified_bullet_and_stores_it(conn):
    text, topic = returned(conn, "- Alpha costs $0.50 (single source, 2026-01-02, verified 2027-01-14) [P110]")
    pv = ks.preview_import(conn, text, NOW)
    assert pv.can_apply, pv.reasons
    ks.apply_import(conn, text, confirmed=True, now=NOW)
    stored = ks.get_doc(conn).sections[topic].parts["Time-sensitive"][0]
    assert stored.verified == "2027-01-14" and stored.date == "2026-01-02"


def test_import_rejects_a_verified_date_after_today_and_changes_nothing(conn):
    text, topic = returned(conn, "- Alpha costs $0.50 (single source, 2026-01-02, verified 2027-01-16) [P110]")   # NOW is 2027-01-15
    pv = ks.preview_import(conn, text, NOW)
    assert not pv.can_apply and any("in the future" in r for r in pv.reasons)
    before = ks._doc_row(conn)["text"]
    with pytest.raises(ks.ImportBlocked):
        ks.apply_import(conn, text, confirmed=True, now=NOW)
    assert ks._doc_row(conn)["text"] == before and ks.get_item(conn, 110)["state"] == "pending"


def test_a_verified_date_before_the_source_date_is_a_warning(conn):
    text, _ = returned(conn, "- Alpha costs $0.50 (single source, 2026-01-02, verified 2025-06-01) [P110]")
    pv = ks.preview_import(conn, text, NOW)
    assert pv.can_apply and any("before the source date" in w for w in pv.warnings)
