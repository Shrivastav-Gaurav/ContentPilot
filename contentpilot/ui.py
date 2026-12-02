"""Streamlit pieces shared by several pages. Pages call these; they hold no business logic."""
import streamlit as st

from contentpilot.copilot import listing, service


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
