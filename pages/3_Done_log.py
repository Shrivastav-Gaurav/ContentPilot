"""Done log: everything you (or the rules) did with a post, newest first."""
from datetime import datetime

import streamlit as st
from dotenv import load_dotenv

from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import knowledge_update as ku
from contentpilot.copilot import service
from contentpilot.copilot.display import action_label, md
from contentpilot.ui import open_postpilot_button

load_dotenv()

st.set_page_config(page_title="Done log — ContentPilot", page_icon="✅")
st.title("Done log")

st.session_state.setdefault("done_flash", None)

_notes = service.read_notes()
if _notes:
    st.download_button("Download notes.md", _notes, file_name="notes.md", mime="text/markdown",
                       help="The notes file lives on the server; this saves a copy to your device.")


def do_move_back(source_id: int, title: str) -> None:
    try:
        with service.transaction() as conn:
            service.move_back_to_inbox(conn, source_id)
        st.session_state.done_flash = ("success", f"Moved back to Inbox: {title}")
    except Exception as exc:
        st.session_state.done_flash = ("error", f"Could not move it back: {exc}")


with service.transaction() as conn:
    action_types = service.done_action_types(conn)

action = st.selectbox("Action", ["All"] + action_types,
                      format_func=lambda a: "All actions" if a == "All" else action_label(a))

if st.session_state.done_flash:
    kind, msg = st.session_state.done_flash
    getattr(st, kind)(msg.replace("$", r"\$"))  # "$" pairs would render as LaTeX
    st.session_state.done_flash = None

with service.transaction() as conn:
    rows = service.list_done(conn, limit=300, action=None if action == "All" else action)
    in_document = {i["source_id"]: i["incorporated_in_rev"] for i in ks.list_items(conn, ("incorporated",))}
    updates = [e for e in ks.list_exports(conn, 10) if e["applied_at"]]
    runs = ku.list_runs(conn, 15)

mine = [r for r in rows if not r["automatic"]]
auto = [r for r in rows if r["automatic"]]


def _when(ts: int) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d:%a} {d:%b} {d.day}, {d:%H:%M}"


def render(r: dict) -> None:
    with st.container(border=True, key=f"row_{r['id']}"):
        where = f" → {md(r['destination'])}" if r["destination"] else ""
        st.caption(f"{_when(r['created_at'])} · **{action_label(r['action'])}**{where}")
        st.markdown(f"**{md(r['display_title'])}**")
        if r["note"]:
            st.write(md(r["note"]))
        st.markdown(f"[Open original]({r['canonical_url']})")
        if r["action"] == "send_postpilot":
            with service.transaction() as _c:
                open_postpilot_button(_c, r["source_id"], f"pp_done_{r['id']}")
        if r["undone_at"]:
            st.caption(f"Moved back to Inbox {_when(r['undone_at'])}")
        elif r["source_id"] in in_document:
            st.caption(f"In the knowledge document (revision {in_document[r['source_id']]}). It cannot be undone; "
                       "use Restore previous on the Knowledge page to undo a whole update.")
        elif r["post_status"] and r["post_status"] != "open":
            st.button("Move back to Inbox", key=f"back_{r['id']}", on_click=do_move_back,
                      args=(r["source_id"], r["display_title"]))


RUN_LABEL = {"applied": "applied", "waiting": "waiting for confirmation", "failed": "failed", "declined": "declined",
             "queued": "queued", "running": "running"}
if updates or runs:
    with st.expander(f"Knowledge document updates ({len(updates) + len(runs)})"):
        for r in runs:
            when = datetime.fromtimestamp(r["updated_at"])
            what = "Quick notes added" if r["kind"] == "quick" else "Bulk run"
            st.write(f"{what} {RUN_LABEL.get(r['state'], r['state'])} · {when:%b} {when.day}, {when:%H:%M} · "
                     f"{md(r['message'] or '')}")
        for u in updates:
            st.write(f"{u['export_id']} imported as revision {u['applied_rev']}: {len(u['post_ids'])} post(s) "
                     f"· {datetime.fromtimestamp(u['applied_at']):%b} {datetime.fromtimestamp(u['applied_at']).day}")

st.caption(f"{len(mine)} by you · {len(auto)} automatic")
if not mine:
    st.info("Nothing here yet. Actions you take in the Inbox show up here.")
for r in mine:
    render(r)

if auto:
    with st.expander(f"Done automatically ({len(auto)})", expanded=False):
        for r in auto:
            render(r)
