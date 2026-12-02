"""Knowledge: one running document, enriched from the posts you add.

Export the pending posts for Claude, import the file it returns, check the diff, replace the document.
Loading this page makes no model call. Every button writes through the service layer.
"""
import time
from datetime import date

import streamlit as st
from dotenv import load_dotenv

from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import listing, service
from contentpilot.copilot.display import fmt_date, md
from contentpilot.ui import sort_filter_controls

load_dotenv()

st.set_page_config(page_title="Knowledge — ContentPilot", page_icon="📚")
st.title("Knowledge")

st.session_state.setdefault("kn_flash", None)
st.session_state.setdefault("kn_export", None)        # the export just made (text is not stored in the database)
st.session_state.setdefault("kn_upload_n", 0)


def _flash(kind: str, text: str) -> None:
    st.session_state.kn_flash = (kind, text)


def run(fn, ok_msg: str | None = None):
    """Do one service call in its own transaction; show errors instead of a stack trace."""
    try:
        with service.transaction() as conn:
            out = fn(conn)
        if ok_msg:
            _flash("success", ok_msg)
        return out
    except Exception as exc:
        _flash("error", str(exc))
        return None


if st.session_state.kn_flash:
    kind, text = st.session_state.kn_flash
    getattr(st, kind)(text.replace("$", r"\$"))
    st.session_state.kn_flash = None

now = int(time.time())
with service.transaction() as conn:
    view = ks.doc_view(conn, now)
    counts = ks.pending_counts(conn)
    topics = ks.list_topics(conn)
    items = ks.list_items(conn)
    exports = ks.list_exports(conn, 5)
doc: kn.Doc = view["doc"]

c1, c2, c3, c4 = st.columns(4)
c1.metric("Revision", doc.rev)
c2.metric("In next batch", counts["batch"])
c3.metric("Unsorted", counts["unsorted"])
c4.metric("Excluded", counts["excluded"])

tab_doc, tab_batch, tab_export, tab_import, tab_topics = st.tabs(
    ["Document", "Pending batch", "Export for Claude", "Import", "Topics"])


# --- (a) the document --------------------------------------------------------------------------------------------

@st.dialog("Restore previous version")
def confirm_restore() -> None:
    st.write("Go back to the document as it was before the last update? Posts that update added go back to the "
             "pending batch, and the revision number moves forward.")
    a, b = st.columns(2)
    if a.button("Restore", type="primary", width="stretch"):
        res = run(lambda conn: ks.restore_previous(conn))
        if res:
            _flash("success", f"Restored. Now revision {res['revision']}; {res['posts_back_to_pending']} post(s) are pending again.")
        st.rerun()
    if b.button("Cancel", width="stretch"):
        st.rerun()


with tab_doc:
    today = date.today()
    st.download_button("Download the document (.md)", view["text"], file_name="knowledge.md", mime="text/markdown",
                       key="dl_doc")
    st.caption("Established = the best-supported points; a single-source point can be there, and the source count on each "
               "point shows how many sources back it.")
    st.caption(f"Revision {doc.rev}. 'May be outdated' appears on time-sensitive points whose newest source is more than "
               f"{view['outdated_days']} days old (computed here, not by the model).")
    any_content = False
    for tid, sec in doc.sections.items():
        body = kn.section_markdown(sec, today, view["urls"], view["outdated_days"])
        n = len(sec.cited())
        if not body:
            continue
        any_content = True
        with st.expander(f"{sec.heading} ({n} source{'s' if n != 1 else ''})"):
            st.markdown(body, unsafe_allow_html=True)
    if not any_content:
        st.info("The document is empty. Add posts to Knowledge from the Inbox, then export them for Claude.")
    if doc.appendix.strip():
        with st.expander("Imported notes"):
            st.markdown(doc.appendix)
    st.button("Restore previous", disabled=view["backups"] == 0, on_click=confirm_restore,
              help=None if view["backups"] else "No earlier version yet.")
    if view["backups"]:
        st.caption("Restoring again goes back one more version and can remove earlier posts from the document.")

# --- (b) the pending batch ----------------------------------------------------------------------------------------

def do_topics(source_id: int, key: str, name_ids: dict) -> None:
    run(lambda conn: ks.set_item_topics(conn, source_id, [name_ids[n] for n in st.session_state[key]]))


def do_override(source_id: int) -> None:
    run(lambda conn: ks.override_excluded(conn, source_id), "Included. It goes into the next export, marked as your decision.")


with tab_batch:
    sort, within = sort_filter_controls(now)
    name_ids = {t["name"]: t["id"] for t in topics if not t["is_system"]}
    pending = listing.apply([i for i in items if i["state"] == "pending"], sort, within, now)
    excluded = [i for i in items if i["state"] == "excluded"]

    def primary(item: dict) -> int:
        real = [t["id"] for t in item["topics"] if t["id"] != ks.UNSORTED_ID]
        return real[0] if real else ks.UNSORTED_ID

    groups: dict[int, list[dict]] = {}
    for item in pending:
        groups.setdefault(primary(item), []).append(item)
    if not pending:
        st.info("Nothing pending. Use 'Add to Knowledge' on a post in the Inbox.")
    for t in topics:
        rows = groups.get(t["id"])
        if not rows:
            continue
        st.subheader(f"{t['name']} ({len(rows)})")
        if t["is_system"]:
            st.caption("No topic yet: these stay out of every export until you give them one.")
        for item in rows:
            sid = item["source_id"]
            with st.container(border=True, key=f"kb_{sid}"):
                tag = listing.open_tag({"saved_ts": item["added_at"]}, now)
                st.markdown(f"**{md(item['display_title'])}**" + (f"  :gray-badge[{tag}]" if tag else ""))
                st.caption(f"{md(item['publisher'] or 'Unknown publisher')} · {fmt_date(item['published_at'])} · "
                           f"[Open original]({item['canonical_url']})")
                key = f"kb_topics_{sid}"
                st.multiselect("Topics", list(name_ids), key=key,
                               default=[x["name"] for x in item["topics"] if x["id"] != ks.UNSORTED_ID],
                               on_change=do_topics, args=(sid, key, name_ids))
    if excluded:
        st.subheader(f"Excluded by the relevance check ({len(excluded)})")
        st.caption("Claude left these out of the document, with a reason. Include one anyway and the next export "
                   "tells Claude to use it.")
        for item in excluded:
            sid = item["source_id"]
            with st.container(border=True, key=f"kx_{sid}"):
                st.markdown(f"**{md(item['display_title'])}**")
                st.caption(f"Reason: {md(item['exclusion_reason'] or 'none given')} · [Open original]({item['canonical_url']})")
                st.button("Include anyway", key=f"kx_btn_{sid}", on_click=do_override, args=(sid,))

# --- (c) export ----------------------------------------------------------------------------------------------------

def make_export() -> None:
    res = run(lambda conn: ks.create_export(conn))
    if res:
        st.session_state.kn_export = res


with tab_export:
    batch = [i for i in items if i["state"] == "pending" and any(t["id"] != ks.UNSORTED_ID for t in i["topics"])]
    st.write(f"**{len(batch)}** pending post(s) with a topic would be exported. Exporting changes nothing: the posts stay "
             "pending until you import Claude's answer.")
    st.button("Export for Claude", type="primary", disabled=not batch, on_click=make_export)
    ex = st.session_state.kn_export
    if ex:
        st.success(f"{ex['export_id']}: {len(ex['post_ids'])} post(s) in {len(ex['sections'])} section(s), "
                   f"from document revision {ex['base_rev']}.")
        st.download_button("Download the export (.md)", ex["text"], file_name=ex["filename"], mime="text/markdown",
                           key="dl_export", type="primary")
        st.markdown("1. Upload the file to Claude (your subscription) and say: *Follow the instructions in the file.*  \n"
                    "2. Save Claude's reply as a `.md` file.  \n3. Open the **Import** tab and upload it.")
        with st.expander("Preview the file"):
            st.code(ex["text"], language="markdown", wrap_lines=True, height=400)
        st.caption("This file is not kept by the app. If you lose it, export again.")
    if exports:
        with st.expander("Recent exports"):
            for e in exports:
                st.write(f"{e['export_id']} · {len(e['post_ids'])} posts · from revision {e['base_rev']} · "
                         + (f"imported as revision {e['applied_rev']}" if e["applied_at"] else "not imported"))

# --- (d) import ------------------------------------------------------------------------------------------------------

def do_apply(text: str, partial: bool) -> None:
    res = run(lambda conn: ks.apply_import(conn, text, confirmed=True, allow_partial=partial))
    if res:
        _flash("success", f"Done: revision {res['revision']}. {res['incorporated']} post(s) added to the document, "
                          f"{res['excluded']} left out with a reason.")
        st.session_state.kn_upload_n += 1


with tab_import:
    up = st.file_uploader("The file Claude returned (.md)", type=["md", "txt"], key=f"kn_upload_{st.session_state.kn_upload_n}")
    if up is not None:
        text = up.getvalue().decode("utf-8", errors="replace")
        with service.transaction() as conn:
            pv = ks.preview_import(conn, text, now)
        if pv.reasons:
            st.error("This file cannot be imported. Nothing was changed.")
            for r in pv.reasons:
                st.markdown(f"- {md(r)}")
        for w in pv.warnings:
            st.warning(w)
        if pv.diffs:
            st.subheader("What would change")
            for tid_, d in pv.diffs.items():
                with st.expander(f"{d.heading}: +{len(d.added)} / −{len(d.removed)}", expanded=d.changed):
                    st.code("\n".join([f"- {x}" for x in d.removed] + [f"+ {x}" for x in d.added]) or "(no change)",
                            language="diff", wrap_lines=True)
        if pv.can_apply:
            ok = st.checkbox("I have read the changes above and want to replace the document", key="kn_confirm")
            partial_ok = True
            if pv.partial:
                partial_ok = st.checkbox("Apply only the exported sections onto the newer document", key="kn_partial")
            st.button("Apply update", type="primary", disabled=not (ok and partial_ok), on_click=do_apply,
                      args=(text, pv.partial))
            st.caption("The old document is kept (last 10), so Restore previous can undo this.")

# --- topics --------------------------------------------------------------------------------------------------------------

def do_add_topic() -> None:
    name = st.session_state.get("kn_new_topic", "")
    if run(lambda conn: ks.add_topic(conn, name), f"Added topic '{name.strip()}'.") is not None:
        st.session_state.kn_new_topic = ""


def do_rename() -> None:
    tid_, name = st.session_state.get("kn_rename_pick"), st.session_state.get("kn_rename_to", "")
    if run(lambda conn: ks.rename_topic(conn, tid_, name), "Renamed. Only the heading text changed.") is not None:
        st.session_state.kn_rename_to = ""


def do_merge() -> None:
    a, b = st.session_state.get("kn_merge_from"), st.session_state.get("kn_merge_into")
    res = run(lambda conn: ks.merge_topics(conn, a, b))
    if res:
        _flash("success", f"Merged. {res['moved_bullets']} point(s) moved; document revision is now {res['revision']}.")


with tab_topics:
    real = [t for t in topics if not t["is_system"]]
    st.caption("Each topic has a permanent id. Renaming changes the heading text only; merging moves its points, "
               "citations and posts into the topic you keep. Unsorted is permanent.")
    st.text_input("New topic", key="kn_new_topic")
    st.button("Add topic", on_click=do_add_topic)
    st.divider()
    st.selectbox("Rename", [t["id"] for t in real], format_func=lambda i: next(t["name"] for t in real if t["id"] == i),
                 key="kn_rename_pick")
    st.text_input("New name", key="kn_rename_to")
    st.button("Rename topic", on_click=do_rename)
    st.divider()
    st.selectbox("Merge this topic…", [t["id"] for t in real], key="kn_merge_from",
                 format_func=lambda i: next(t["name"] for t in real if t["id"] == i))
    st.selectbox("…into this one (kept)", [t["id"] for t in real], key="kn_merge_into",
                 format_func=lambda i: next(t["name"] for t in real if t["id"] == i))
    sure = st.checkbox("I understand a merge cannot be undone, except with Restore previous", key="kn_merge_sure")
    st.button("Merge topics", disabled=not sure, on_click=do_merge)
    with st.expander("All topics"):
        for t in topics:
            st.write(f"{t['name']} · {t['pending']} pending")
