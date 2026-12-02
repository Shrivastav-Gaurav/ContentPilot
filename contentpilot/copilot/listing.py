"""Sort and "saved within" for every list page (Inbox, Jobs, Knowledge pending). No Streamlit, no I/O.

"Saved" is the time the post was ingested: sources.saved_at, or sources.fetched_at when saved_at is empty
(older rows). Rows are dicts that carry saved_ts (that value), due_at and published_at.
"""
from contentpilot.copilot.rules import DAY

SORTS = {
    "newest_saved": "Newest saved",
    "oldest_saved": "Oldest saved",
    "due_soonest": "Due soonest",
    "newest_published": "Newest published",
}
DEFAULT_SORT = "newest_saved"
WITHIN = {7: "7 days", 30: "30 days", 90: "90 days", None: "All"}
DEFAULT_WITHIN = None
OPEN_TAG_DAYS = 30
OPEN_TAG = "30d+"

SAVED_TS_SQL = "COALESCE(s.saved_at, s.fetched_at)"


def saved_ts(row: dict) -> int | None:
    return row.get("saved_ts") or row.get("saved_at") or row.get("fetched_at")


def apply(rows: list[dict], sort: str = DEFAULT_SORT, within_days: int | None = DEFAULT_WITHIN,
          now: int = 0) -> list[dict]:
    """Narrow by "saved within", then sort. Missing dates always go last; ties keep their input order."""
    if sort not in SORTS:
        raise ValueError(f"unknown sort {sort!r}")
    out = list(rows)
    if within_days is not None:
        cutoff = now - within_days * DAY
        out = [r for r in out if (saved_ts(r) or 0) >= cutoff]

    def keyed(value_of, newest_first):
        have = [r for r in out if value_of(r) is not None]
        missing = [r for r in out if value_of(r) is None]
        have.sort(key=value_of, reverse=newest_first)   # sort() is stable, also with reverse=True
        return have + missing

    if sort == "newest_saved":
        return keyed(saved_ts, True)
    if sort == "oldest_saved":
        return keyed(saved_ts, False)
    if sort == "due_soonest":
        return keyed(lambda r: r.get("due_at"), False)
    return keyed(lambda r: r.get("published_at"), True)


def open_tag(row: dict, now: int) -> str | None:
    """'30d+' for a post that has waited more than 30 days since it was saved. Never hides anything."""
    ts = saved_ts(row)
    return OPEN_TAG if ts and now - ts > OPEN_TAG_DAYS * DAY else None
