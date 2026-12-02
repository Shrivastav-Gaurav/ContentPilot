"""Sprint 6a: shared sort / "saved within" / 30d+ tag for the list pages."""
import pytest

from contentpilot.copilot import listing, service
from contentpilot.copilot.rules import DAY

NOW = 1_800_000_000


def row(i, saved=None, due=None, published=None, **kw):
    return {"source_id": i, "saved_ts": saved, "due_at": due, "published_at": published, **kw}


ROWS = [
    row(1, saved=NOW - 40 * DAY, due=NOW + 1 * DAY, published=NOW - 50 * DAY),
    row(2, saved=NOW - 3 * DAY, due=NOW + 9 * DAY, published=NOW - 90 * DAY),
    row(3, saved=NOW - 20 * DAY, due=None, published=NOW - 2 * DAY),
    row(4, saved=None, due=NOW - 1 * DAY, published=None),
    row(5, saved=NOW - 100 * DAY, due=NOW + 3 * DAY, published=NOW - 7 * DAY),
]


def ids(rows):
    return [r["source_id"] for r in rows]


def test_default_is_newest_saved_with_missing_dates_last():
    assert listing.DEFAULT_SORT == "newest_saved" and listing.DEFAULT_WITHIN is None
    assert ids(listing.apply(ROWS, now=NOW)) == [2, 3, 1, 5, 4]


def test_each_sort_option():
    assert ids(listing.apply(ROWS, "oldest_saved", now=NOW)) == [5, 1, 3, 2, 4]
    assert ids(listing.apply(ROWS, "due_soonest", now=NOW)) == [4, 1, 5, 2, 3]
    assert ids(listing.apply(ROWS, "newest_published", now=NOW)) == [3, 5, 1, 2, 4]
    with pytest.raises(ValueError):
        listing.apply(ROWS, "random", now=NOW)


def test_saved_within_narrows_and_never_changes_the_sort():
    assert ids(listing.apply(ROWS, "newest_saved", 7, NOW)) == [2]
    assert ids(listing.apply(ROWS, "newest_saved", 30, NOW)) == [2, 3]
    assert ids(listing.apply(ROWS, "oldest_saved", 90, NOW)) == [1, 3, 2]
    assert ids(listing.apply(ROWS, "due_soonest", 90, NOW)) == [1, 2, 3]
    assert ids(listing.apply(ROWS, "newest_saved", None, NOW)) == ids(listing.apply(ROWS, now=NOW))
    assert list(listing.WITHIN) == [7, 30, 90, None]


def test_ties_keep_their_order():
    same = [row(i, saved=NOW - DAY) for i in (3, 1, 2)]
    assert ids(listing.apply(same, now=NOW)) == [3, 1, 2]


def test_open_tag_after_30_days_only():
    assert listing.open_tag(row(1, saved=NOW - 31 * DAY), NOW) == "30d+"
    assert listing.open_tag(row(1, saved=NOW - 30 * DAY), NOW) is None
    assert listing.open_tag(row(1, saved=None), NOW) is None
    assert listing.saved_ts({"saved_at": None, "fetched_at": 5}) == 5       # fetched_at is the fallback


def test_inbox_and_jobs_rows_carry_the_saved_timestamp():
    from contentpilot import db
    c = db.get_connection()
    c.execute("INSERT INTO sources (id, source_type, canonical_url, saved_at, fetched_at) VALUES (1, 'linkedin', 'https://x/1', NULL, 777)")
    c.execute("INSERT INTO sources (id, source_type, canonical_url, saved_at, fetched_at) VALUES (2, 'linkedin', 'https://x/2', 555, 777)")
    for sid, kind in ((1, "learning"), (2, "job")):
        c.execute("INSERT INTO post_state (source_id, post_type, status, due_at) VALUES (?, ?, 'open', ?)", (sid, kind, NOW))
    c.commit()
    inbox = {r["source_id"]: r for r in service.list_inbox(c, now=NOW)}
    assert inbox[1]["saved_ts"] == 777 and inbox[2]["saved_ts"] == 555          # saved_at first, else fetched_at
    c.close()
