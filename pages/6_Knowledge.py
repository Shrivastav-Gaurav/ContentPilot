"""Knowledge: one running document, enriched from the posts you add.

Export the pending posts for Claude, import the file it returns, check the diff, replace the document.
Loading this page makes no model call. Every button writes through the service layer.
"""
import json
import time
from datetime import date, datetime

import streamlit as st
from dotenv import load_dotenv

from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import knowledge_update as ku
from contentpilot.copilot import listing, service
from contentpilot.copilot.display import fmt_date, md
from contentpilot.ui import download_backup_button, sort_filter_controls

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
    last = ku.last_run(conn)
    estimate = ku.estimate_bulk(conn, now)
    active = ku.active_run(conn, now)
    waiting_runs = [r for r in ku.list_runs(conn, 5) if r["state"] == "waiting"]
    settings = ku.get_settings(conn)
doc: kn.Doc = view["doc"]
batch_items = [i for i in items if i["state"] == "pending" and any(t["id"] != ks.UNSORTED_ID for t in i["topics"])]
active_view = bool(active or waiting_runs)

c1, c2, c3, c4 = st.columns(4)
c1.metric("Revision", doc.rev)
c2.metric("In next batch", counts["batch"])
c3.metric("Unsorted", counts["unsorted"])
c4.metric("Excluded", counts["excluded"])

tab_read, tab_update, tab_doc, tab_batch, tab_export, tab_import, tab_topics, tab_settings = st.tabs(
    ["Read", "Update", "Document", "Pending batch", "Export for Claude", "Import", "Topics", "Settings"])



# --- (r) read: one topic at a time, phone friendly ----------------------------------------------------------------------

READ_OPEN = ("For a TPM", "Interview angle")        # open by default; the other parts are collapsed


def _read_md(b: kn.Bullet, part: str) -> str:
    return kn.bullet_markdown(b, part, date.today(), view["urls"], view["outdated_days"]).replace("$", r"\$")


with tab_read:
    rd_q = st.text_input("Search the document", key="kn_read_q", placeholder="Search all topics by keyword",
                         label_visibility="collapsed").strip().lower()
    rd_content = {tid: sec for tid, sec in doc.sections.items() if any(sec.parts[p] for p in kn.PARTS)}
    if not rd_content:
        st.info("The document is empty. Add posts to Knowledge from the Inbox, then update the document from the Update tab.")
    elif rd_q:
        rd_hits = [(sec, part, b) for sec in rd_content.values() for part in kn.PARTS for b in sec.parts[part] if rd_q in b.text.lower()]
        st.caption(f"{len(rd_hits)} point(s) match '{rd_q}'" + (" across all topics" if rd_hits else ""))
        rd_prev = None
        for rd_sec, rd_part, rd_b in rd_hits:
            if rd_sec.topic_id != rd_prev:
                st.markdown(f"**{md(rd_sec.heading)}**")
                rd_prev = rd_sec.topic_id
            st.caption(rd_part)
            st.markdown(_read_md(rd_b, rd_part))
    else:
        rd_names = {tid: sec.heading for tid, sec in rd_content.items()}
        rd_want = st.query_params.get("topic")
        rd_ids = list(rd_names)
        rd_start = rd_ids.index(int(rd_want)) if rd_want and rd_want.isdigit() and int(rd_want) in rd_names else 0
        rd_picked = st.selectbox("Topic", rd_ids, index=rd_start, format_func=rd_names.get, key="kn_read_topic")
        rd_sec = rd_content[rd_picked]
        st.caption(f"Revision {doc.rev} · {len(rd_sec.cited())} source post(s) · points marked ⚠️ may be outdated")
        for rd_part in kn.PARTS:
            rd_bullets = rd_sec.parts[rd_part]
            if not rd_bullets:
                continue
            with st.expander(f"{rd_part} ({len(rd_bullets)})", expanded=rd_part in READ_OPEN):
                for rd_b in rd_bullets:
                    st.markdown(_read_md(rd_b, rd_part))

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
                st.markdown(f"**{md(item['display_title'])}**" + (f"  :gray-badge[{tag}]" if tag else "")
                            + ("  :blue-badge[Has quick notes]" if item.get("noted_in_rev") else ""))
                st.checkbox("Include in Update now (cheap)", value=not item.get("noted_in_rev"), key=f"kq_{sid}")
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


# --- (u) update: the three paths ---------------------------------------------------------------------------------

def do_quick() -> None:
    ids = [i["source_id"] for i in batch_items if st.session_state.get(f"kq_{i['source_id']}", True)]
    if not ids:
        _flash("warning", "Tick at least one post in the Pending batch tab first.")
        return
    res = run(lambda conn: ku.quick_update(conn, ids))
    if res is None:
        return
    bits = [f"{res['noted']} post(s) noted, {res['excluded']} left out with a reason"]
    if res["skipped_already_noted"]:
        bits.append(f"{len(res['skipped_already_noted'])} already had notes")
    if res["failed"]:
        bits.append(f"{len(res['failed'])} could not be noted (try again)")
    if res["stopped"]:
        bits.append("stopped: " + res["stopped"])
    _flash("success" if res["noted"] or res["excluded"] else "warning", "Quick notes added. " + "; ".join(bits) + f". Cost ${res['cost_usd']:.4f}.")


def do_queue_bulk() -> None:
    res = run(lambda conn: ku.queue_bulk(conn))
    if res:
        _flash("success", "Queued. The worker runs it; this page shows its progress.")


def do_confirm_bulk(run_id: int) -> None:
    out = run(lambda conn: ku.confirm_bulk(conn, run_id))
    if out:
        _flash("success", f"Applied: revision {out['revision']}. {out['incorporated']} post(s) added, {out['excluded']} left out with a reason.")


def do_decline_bulk(run_id: int) -> None:
    run(lambda conn: ku.decline_bulk(conn, run_id), "Declined. Nothing was changed.")


def show_run_status(was_active: bool = False) -> None:
    with service.transaction() as c:
        active_now = ku.active_run(c)
        waiting_now = [r for r in ku.list_runs(c, 5) if r["state"] == "waiting"]
        previews = {r["id"]: ku.waiting_preview(c, r["id"]) for r in waiting_now}
    if was_active and not active_now:
        st.rerun()                                   # it finished while you watched: show the new state
    if active_now:
        st.info(f"Bulk run in progress: {active_now['message']}. Spent so far ${active_now['cost_usd']:.2f}.")
    for r in waiting_now:
        pv = previews[r["id"]]
        st.warning("This run finished, but a check raised a warning, so it has not been applied. Read the changes and decide.")
        for w in (pv.warnings if pv else []):
            st.warning(w)
        for d in (pv.diffs.values() if pv else []):
            with st.expander(f"{d.heading}: +{len(d.added)} / \u2212{len(d.removed)}", expanded=d.changed):
                st.code("\n".join([f"- {x}" for x in d.removed] + [f"+ {x}" for x in d.added]) or "(no change)",
                        language="diff", wrap_lines=True)
        okc = st.checkbox("I have read the changes above and want to replace the document", key=f"kn_bulk_ok_{r['id']}")
        a, b = st.columns(2)
        a.button("Apply update", type="primary", disabled=not okc, key=f"kn_bulk_apply_{r['id']}",
                 on_click=do_confirm_bulk, args=(r["id"],))
        b.button("Decline", key=f"kn_bulk_decline_{r['id']}", on_click=do_decline_bulk, args=(r["id"],))


with tab_update:
    if last:
        when = datetime.fromtimestamp(last["updated_at"])
        path = {"quick": "Update now (cheap)", "bulk": "Run batch (strong model)"}.get(last["kind"], last["kind"])
        st.caption(f"Last run: {path} \u00b7 {when:%b} {when.day}, {when:%H:%M} \u00b7 {len(json.loads(last['post_ids']))} post(s) "
                   f"\u00b7 ${last['cost_usd']:.2f} \u00b7 {last['state']}: {last['message'] or ''}".replace("$", r"\$"))
    else:
        st.caption("No update has been run yet.")

    st.subheader("Update now (cheap)")
    st.caption("Use it for a quick look at a few new posts. A cheap model writes short notes under 'New, not yet reviewed'. "
               "The rest of the document is not touched and the posts stay pending until a bulk run or an import folds the notes in.")
    st.button("Update now (cheap)", on_click=do_quick, disabled=not batch_items, key="kn_quick_btn")

    st.subheader("Run batch (strong model)")
    st.caption("Use it when a good number of posts are waiting. A strong model updates each section; it applies itself only when "
               "every check passes, and otherwise waits for you.")
    est = estimate
    if est["posts"]:
        st.write(f"**{est['posts']}** post(s) in **{est['sections']}** section(s) \u00b7 about {est['chars_in']:,} characters in, "
                 f"about {est['chars_out']:,} out \u00b7 estimated **${est['est_usd']:.2f}** with {est['model']}  \n"
                 f"Per-run cap ${est['per_run_cap_usd']:.2f} \u00b7 left of today's cap ${est['daily_left_usd']:.2f}".replace("$", r"\$"))
    if est["reason"]:
        st.warning(est["reason"].replace("$", r"\$"))
    st.button("Run batch (strong model)", type="primary", on_click=do_queue_bulk, key="kn_bulk_btn",
              disabled=(not est["can_run"]) or bool(active))
    if active_view:
        if active:
            st.fragment(run_every=4)(show_run_status)(True)
        else:
            show_run_status()

    st.subheader("Export for Claude")
    st.caption("Use it when you want the best quality and are happy to do two steps by hand with your own Claude subscription. "
               "It costs nothing here.")
    st.button("Export for Claude", on_click=make_export, disabled=not batch_items, key="kn_export_btn_top")
    ex_top = st.session_state.kn_export
    if ex_top:
        st.download_button("Download the export (.md)", ex_top["text"], file_name=ex_top["filename"], mime="text/markdown",
                           key="dl_export_top")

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


# --- settings --------------------------------------------------------------------------------------------------------------

def do_save_settings() -> None:
    run(lambda conn: ku.save_settings(
        conn, outdated_days=int(st.session_state.kn_set_days), per_run_cap_usd=float(st.session_state.kn_set_cap),
        strong_model=st.session_state.kn_set_model, quick_notes_cheap=bool(st.session_state.kn_set_cheap)), "Settings saved.")


with tab_settings:
    cfg = settings
    st.number_input("Mark time-sensitive points as outdated after (days)", min_value=1, value=cfg["outdated_days"], step=15, key="kn_set_days")
    st.number_input("Per-run cap for a bulk run (USD)", min_value=0.0, value=cfg["per_run_cap_usd"], step=0.25, format="%.2f", key="kn_set_cap")
    st.text_input("Strong model id (bulk run)", value=cfg["strong_model"], key="kn_set_model")
    st.checkbox("Use the cheap model for quick notes", value=cfg["quick_notes_cheap"], key="kn_set_cheap",
                help="Off: quick notes use the strong model too (costs more).")
    st.button("Save settings", on_click=do_save_settings)
    st.subheader("Backup")
    st.caption("Downloads a fresh, consistent copy of the whole database (gzipped) to this device. The nightly copies stay on the server.")
    download_backup_button("knowledge")
    st.caption(f"The daily cap on all API spending is ${cfg['daily_cap_usd']:.2f} (setting api.daily_cap_usd). Web verification of "
               "time-sensitive claims is not offered in this version: a bulk run has no web access and cannot add a "
               "'verified' date. Use Export for Claude when you want claims checked on the web.".replace("$", r"\$"))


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
