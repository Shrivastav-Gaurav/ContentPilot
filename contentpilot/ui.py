"""Streamlit pieces shared by several pages. Pages call these; they hold no business logic."""
import time

import streamlit as st

from contentpilot import backup, db
from contentpilot.copilot import listing, service


def download_backup_button(key: str) -> None:
    """Download a fresh gzipped, consistent copy of the database through the app (tailnet only, like the rest).
    The copy is made only when the button is pressed."""
    st.download_button("Download backup (.sqlite3.gz)", data=lambda: backup.gzip_snapshot_bytes(db._DB_PATH),
                       file_name=backup.backup_filename(time.time()), mime="application/gzip", key=f"dlbk_{key}",
                       help="A complete copy of the database made right now. Keep it somewhere safe: it holds all your posts, "
                            "notes and the knowledge document.")


def open_postpilot_button(conn, source_id: int, key: str) -> None:
    """The one 'Open PostPilot' link button (new tab, idea and original post pre-filled). Used on the Inbox,
    in Triage mode, in the Done log and in Search, so the link is built in exactly one place."""
    st.link_button("Open PostPilot ↗", service.postpilot_link(conn, source_id)[0], width="stretch", key=key)


_SORT_KEY, _WITHIN_KEY = "list_sort", "list_within"


def sort_filter_controls(now: int) -> tuple[str, int | None]:
    """The same two dropdowns, in the same place, on Inbox, Jobs and Knowledge. Choices are kept in the
    session (under keys of their own, because a widget's own state is dropped when you change page)."""
    st.session_state.setdefault(_SORT_KEY, listing.DEFAULT_SORT)
    st.session_state.setdefault(_WITHIN_KEY, listing.DEFAULT_WITHIN)

    def remember(key: str, widget_key: str) -> None:
        st.session_state[key] = st.session_state[widget_key]

    c1, c2 = st.columns(2)
    sorts, withins = list(listing.SORTS), list(listing.WITHIN)
    c1.selectbox("Sort by", sorts, index=sorts.index(st.session_state[_SORT_KEY]), format_func=listing.SORTS.get,
                 key="list_sort_w", on_change=remember, args=(_SORT_KEY, "list_sort_w"))
    c2.selectbox("Saved within", withins, index=withins.index(st.session_state[_WITHIN_KEY]),
                 format_func=listing.WITHIN.get, key="list_within_w", on_change=remember,
                 args=(_WITHIN_KEY, "list_within_w"))
    return st.session_state[_SORT_KEY], st.session_state[_WITHIN_KEY]
