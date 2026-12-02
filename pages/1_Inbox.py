"""Inbox: open posts, newest saved first by default. Every button writes through the service layer."""
import time
from zoneinfo import ZoneInfo

import streamlit as st
from dotenv import load_dotenv

from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import listing, service
from contentpilot.copilot.display import action_label, due_badge, fmt_date, md, type_badge
from contentpilot.copilot.rules import TYPE_LABELS
from contentpilot.fetchers.base import FetchBlockedError, FetchUnavailableError
from contentpilot.ui import open_postpilot_button, sort_filter_controls

load_dotenv()

st.set_page_config(page_title="Inbox — ContentPilot", page_icon="📥")
st.title("Inbox")

READ = ("Mark read", "read", None)
DISMISS = ("Dismiss", "dismiss", None)
KNOWLEDGE = ("Add to Knowledge", "knowledge_add", None)
BUTTONS = {
    "job": [("Shortlist", "shortlist", "Job shortlist"), KNOWLEDGE, READ, DISMISS],
    "learning": [KNOWLEDGE, READ, DISMISS],
    "post_idea": [("Send to PostPilot", "send_postpilot", "PostPilot"), KNOWLEDGE, READ, DISMISS],
    "tool": [("Park", "park", "Parked tools"), KNOWLEDGE, READ, DISMISS],
}
# Post-idea actions that can both happen to one post.
INDEPENDENT = {"send_postpilot", "knowledge_add"}

st.session_state.setdefault("acted", {})   # source_id -> list of actions done this session
st.session_state.setdefault("flash", None)


def _flash(kind: str, text: str) -> None:
    st.session_state.flash = (kind, text)


def do_action(source_id: int, action: str, destination: str | None) -> None:
    try:
        with service.transaction() as conn:
            if action == "knowledge_add":
                ids = {t["name"]: t["id"] for t in ks.list_topics(conn, include_unsorted=False)}
                picked = [ids[n] for n in st.session_state.get(f"ktopics_{source_id}", []) if n in ids]
                res = ks.add_to_knowledge(conn, source_id, picked)
                if res["already"]:
                    _flash("info", "Already added to Knowledge.")
                elif res["note"]:
                    _flash("warning", res["note"])
            elif action == "send_postpilot":
                res = service.send_to_postpilot(conn, source_id)
                if res["already_sent"]:
                    _flash("info", "Already sent to PostPilot. Use Open PostPilot to see it there.")
                elif res["shortened"]:
                    _flash("warning", f"Sent to PostPilot. The idea was shortened to {service.POSTPILOT_IDEA_MAX} "
                                      "characters to fit the link.")
            else:
                service.record_action(conn, source_id, action, destination=destination)
        done_here = st.session_state.acted.setdefault(source_id, [])
        if action not in done_here:
            done_here.append(action)
    except Exception as exc:
        _flash("error", f"Could not record that: {exc}")


def do_keep(source_id: int) -> None:
    try:
        with service.transaction() as conn:
            service.keep_post(conn, source_id)
        _flash("success", "Kept. It will come back in a week.")
    except Exception as exc:
        _flash("error", f"Could not keep it: {exc}")


def do_dismiss_decide(source_id: int) -> None:
    try:
        with service.transaction() as conn:
            service.record_action(conn, source_id, "dismiss")
        _flash("success", "Dismissed. You can still find it in Search.")
    except Exception as exc:
        _flash("error", f"Could not dismiss it: {exc}")


def do_change_topics(source_id: int, widget_key: str, name_ids: dict) -> None:
    try:
        with service.transaction() as conn:
            ks.set_item_topics(conn, source_id, [name_ids[n] for n in st.session_state[widget_key]])
    except Exception as exc:
        _flash("error", f"Could not change the topics: {exc}")


def do_move_back(source_id: int) -> None:
    try:
        with service.transaction() as conn:
            service.move_back_to_inbox(conn, source_id)
        st.session_state.acted.pop(source_id, None)
    except Exception as exc:
        _flash("error", f"Could not move it back: {exc}")


def do_dismiss_blocked(source_id: int) -> None:
    try:
        with service.transaction() as conn:
            service.dismiss_needs_text(conn, source_id)
    except Exception as exc:
        _flash("error", f"Could not dismiss it: {exc}")


def render_needs_text() -> None:
    """Saved links that could not be read (login wall): paste the text to move them into the Inbox, or dismiss."""
    with service.transaction() as _c:
        blocked = service.list_needs_text(_c)
    if not blocked:
        return
    with st.container(border=True, key="needs_text"):
        st.markdown(f"**Needs text ({len(blocked)})**")
        st.caption("ContentPilot could not read these (login wall). Paste the post text and they join the Inbox.")
        for b in blocked:
            sid = b["source_id"]
            st.markdown(f"[{md(b['title'] or b['canonical_url'])}]({b['canonical_url']})")
            st.caption(f"Saved {fmt_date(b['saved_ts'])}")
            st.link_button("Paste the text", f"/share/paste?id={sid}", width="stretch", key=f"paste_{sid}")
            st.button("Dismiss", key=f"nt_dismiss_{sid}", on_click=do_dismiss_blocked, args=(sid,), width="stretch")


# --- Triage mode: one post at a time (phone friendly) ------------------------------------------------------------
# Every button calls the same service function the normal Inbox uses. "Later" only hides the post for this session.

TZ = ZoneInfo("Asia/Kolkata")
TYPE_BUTTON = {"job": ("Shortlist", "shortlist", "Job shortlist"), "post_idea": ("Send to PostPilot", "send_postpilot", "PostPilot"),
               "tool": ("Park", "park", "Parked tools")}
st.session_state.setdefault("tri_later", [])     # source ids skipped for now; nothing is written for them
st.session_state.setdefault("tri_last", None)    # (source_id, action) of the last thing done, for the Open PostPilot link


def set_mode() -> None:
    if st.session_state.triage_mode:
        st.query_params["mode"] = "triage"
    elif "mode" in st.query_params:
        del st.query_params["mode"]


triage_on = st.toggle("Triage mode: one post at a time", value=st.query_params.get("mode") == "triage", key="triage_mode",
                      on_change=set_mode, help="Clear the backlog from your phone. Also reachable at /Inbox?mode=triage")


def tri_act(source_id: int, action: str, destination: str | None) -> None:
    do_action(source_id, action, destination)
    st.session_state.tri_last = (source_id, action)


def tri_later(source_id: int) -> None:
    st.session_state.tri_later.append(source_id)


def tri_show_skipped() -> None:
    st.session_state.tri_later = []


def tri_suggest(source_id: int) -> None:
    try:
        with service.transaction() as conn:
            ids, _ = ks.propose_topics(conn, source_id)
            names = {t["id"]: t["name"] for t in ks.list_topics(conn, include_unsorted=False)}
        st.session_state[f"ktopics_{source_id}"] = [names[i] for i in ids if i in names]
        if not ids:
            _flash("info", "No topic fits clearly. Pick one, or Add to Knowledge and it goes to Unsorted.")
    except Exception as exc:
        _flash("error", f"Could not suggest topics: {exc}")


if triage_on:
    now = int(time.time())
    sort, within = sort_filter_controls(now)
    with service.transaction() as conn:
        rows = service.list_inbox(conn, now=now)
        done_count = service.done_today(conn, now, TZ)
        topic_choices = [t["name"] for t in ks.list_topics(conn, include_unsorted=False)]
    ordered = listing.apply(rows, sort, within, now)
    later = set(st.session_state.tri_later)
    queue = [r for r in ordered if r["source_id"] not in later]
    skipped = len(ordered) - len(queue)
    st.markdown(f"**{len(queue)} left · {done_count} done today**" + (f" · {skipped} skipped for now" if skipped else ""))
    if st.session_state.flash:
        kind, text = st.session_state.flash
        getattr(st, kind)(text.replace("$", r"\$"))
        st.session_state.flash = None
    render_needs_text()
    last = st.session_state.tri_last
    if last and last[1] == "send_postpilot":
        st.success("Sent to PostPilot. Open it to write the post.")
        with service.transaction() as _c:
            open_postpilot_button(_c, last[0], "pp_last")
    if not queue:
        st.success("Nothing left to triage." if not skipped else "That is all for now.")
        if skipped:
            st.button(f"Show the {skipped} skipped post(s) again", on_click=tri_show_skipped, width="stretch")
        st.stop()
    r = queue[0]
    sid = r["source_id"]
    with st.container(border=True, key=f"tri_{sid}"):
        tag = listing.open_tag(r, now)
        st.markdown(" ".join(b for b in (type_badge(r["post_type"]), f":gray-badge[{tag}]" if tag else "") if b))
        st.markdown(f"### {md(r['display_title'])}")
        st.caption(f"{md(r['publisher'] or 'Unknown author')} · Published {fmt_date(r['published_at'])} · "
                   f"Saved {fmt_date(r['saved_ts'])}")
        if r["summary"]:
            st.write(md(r["summary"]))
        if r["suggested_action"]:
            st.markdown(f"➜ _{md(r['suggested_action'])}_")
        st.markdown(f"[Open original]({r['canonical_url']})")
        if r["post_type"] == "post_idea":
            with service.transaction() as _c:
                open_postpilot_button(_c, sid, f"pp_{sid}")
        st.multiselect("Topics for Knowledge (use Suggest topics, or pick; empty = suggested when you add it)",
                       topic_choices, key=f"ktopics_{sid}")
        st.button("Suggest topics", key=f"tri_suggest_{sid}", on_click=tri_suggest, args=(sid,), width="stretch")
    st.button("Add to Knowledge", key=f"tri_{sid}_knowledge_add", type="primary", on_click=tri_act,
              args=(sid, "knowledge_add", None), width="stretch")
    st.button("Dismiss", key=f"tri_{sid}_dismiss", on_click=tri_act, args=(sid, "dismiss", None), width="stretch")
    st.button("Mark read", key=f"tri_{sid}_read", on_click=tri_act, args=(sid, "read", None), width="stretch")
    st.button("Later", key=f"tri_{sid}_later", on_click=tri_later, args=(sid,), width="stretch",
              help="Skip it for this session only. Nothing is changed.")
    if r["post_type"] in TYPE_BUTTON:
        label, action, dest = TYPE_BUTTON[r["post_type"]]
        st.button(label, key=f"tri_{sid}_{action}", on_click=tri_act, args=(sid, action, dest), width="stretch")
    st.stop()


# --- Add a link ------------------------------------------------------------------

with st.form("add_link", clear_on_submit=True):
    url = st.text_input("Add a link", placeholder="https://www.linkedin.com/posts/…")
    intent = st.text_input("What do you want from it?", placeholder="e.g. apply if it's a senior TPM role")
    submitted = st.form_submit_button("Add", type="primary")

if submitted:
    if not url.strip():
        st.warning("Paste a link first.")
    else:
        try:
            with st.spinner("Fetching and sorting…"):
                with service.transaction() as conn:
                    res = service.add_link(conn, url, intent)
            post = res["post"]
            title = md(post["display_title"])
            stats = res["triage"]
            if not res["new"]:
                st.info(f"Already saved: **{title}** ({TYPE_LABELS.get(post['post_type'], 'not sorted')}, "
                        f"{post['status']}). Find it in Search to move it back to the Inbox.")
            elif stats and stats["stopped_by_cap"]:
                st.warning(f"Saved **{title}**, but today's triage budget is used up. It will be sorted on the next run.")
            elif stats and stats["errors"]:
                st.warning(f"Saved **{title}**, but triage failed. It will be retried on the next run.")
            elif post["status"] == "open":
                st.success(f"Added **{title}** as {TYPE_LABELS.get(post['post_type'])}.")
            else:
                st.info(f"Saved **{title}**: sorted as {TYPE_LABELS.get(post['post_type'])} and "
                        f"{post['status']} automatically. It's in the Done log.")
        except FetchBlockedError as exc:
            st.error(f"Couldn't read that page (login wall or sign-up page). {exc}")
        except FetchUnavailableError as exc:
            st.error(f"That page doesn't exist or has no content. {exc}")
        except Exception as exc:
            st.error(f"Something went wrong: {exc}")

with st.expander("Scan LinkedIn Saved"):
    st.caption("Opens a browser, collects your saved posts and queues them for the worker "
               "(`python -m contentpilot.worker`). New posts are sorted into the Inbox when the job finishes.")
    if st.button("Scan LinkedIn Saved Now"):
        try:
            from contentpilot.worker import trigger_saved_scan

            with st.spinner("Opening LinkedIn and scanning saved posts… (a browser window will appear)"):
                job_id = trigger_saved_scan()
            st.success(f"Scan queued as job #{job_id}. Refresh this page after the worker finishes.")
        except Exception as exc:
            st.error(f"Could not start scan: {exc}")

if st.session_state.flash:
    kind, text = st.session_state.flash
    getattr(st, kind)(text.replace("$", r"\$"))  # "$0.10 … $0.25" would render as LaTeX
    st.session_state.flash = None

render_needs_text()

# --- Keep or dismiss? (posts that were in the daily email twice with no action) ----------

with service.transaction() as _c:
    decide_rows = service.list_decide(_c, int(time.time()))
if decide_rows:
    with st.container(border=True, key="decide_strip"):
        st.markdown(f"**Keep or dismiss?** ({len(decide_rows)})")
        st.caption("These were in your daily email twice with no action. Nothing is dismissed unless you choose it.")
        for d in decide_rows:
            sid = d["source_id"]
            st.markdown(f"{type_badge(d['post_type'])} **{md(d['display_title'])}**")
            st.caption(f"{md(d['publisher'] or 'Unknown publisher')} · [Open original]({d['canonical_url']})")
            k1, k2 = st.columns(2)
            k1.button("Keep (+7 days)", key=f"keep_{sid}", on_click=do_keep, args=(sid,), type="primary", width="stretch")
            k2.button("Dismiss", key=f"dismiss_decide_{sid}", on_click=do_dismiss_decide, args=(sid,), width="stretch")

# --- List --------------------------------------------------------------------------

now = int(time.time())
sort, within = sort_filter_controls(now)    # same two dropdowns, same place, on Inbox, Jobs and Knowledge
FILTERS = {"All": None, "Job": "job", "Learning": "learning", "Post idea": "post_idea", "Tool": "tool"}
choice = st.pills("Show", list(FILTERS), default="All", required=True, key="inbox_filter", label_visibility="collapsed")
post_type = FILTERS.get(choice or "All")

with service.transaction() as conn:
    rows = service.list_inbox(conn, now=now, post_type=post_type)
    open_ids = {r["source_id"] for r in rows}
    acted_rows = []
    for sid in list(st.session_state.acted):
        post = service.get_post(conn, sid)
        if post is None or post["status"] == "open":  # moved back elsewhere: show as a normal row
            st.session_state.acted.pop(sid, None)
            continue
        if sid not in open_ids and (post_type is None or post["post_type"] == post_type):
            acted_rows.append(post)
    kitems = {sid: ks.get_item(conn, sid)
              for sid, acts in st.session_state.acted.items() if "knowledge_add" in acts}
    topic_choices = {t["name"]: t["id"] for t in ks.list_topics(conn, include_unsorted=False)}

items = listing.apply(rows + acted_rows, sort, within, now)
focus = st.query_params.get("post")   # link from the daily email: show that one post
if focus and focus.isdigit():
    items = [r for r in items if r["source_id"] == int(focus)]
    st.info("Showing the post from your email." if items else "That post is no longer in the Inbox.")
    if st.button("Show the whole Inbox"):
        st.query_params.clear()
        st.rerun()
st.caption(f"{len(rows)} open" + (f" · {len(acted_rows)} handled just now" if acted_rows else ""))

if not items:
    st.info("Nothing waiting here. Add a link above, or run a scan.")


def render_row(r: dict) -> None:
    sid = r["source_id"]
    done = st.session_state.acted.get(sid, [])
    with st.container(border=True, key=f"row_{sid}"):
        tag = listing.open_tag(r, now)
        st.markdown(" ".join(b for b in (type_badge(r["post_type"]), "" if done else due_badge(r["due_at"], now),
                                         f":gray-badge[{tag}]" if tag and not done else "") if b))
        st.markdown(f"**{md(r['display_title'])}**")
        st.caption(f"{md(r['publisher'] or 'Unknown publisher')} · {fmt_date(r['published_at'])}")
        if r["summary"]:
            st.write(md(r["summary"]))
        if r["suggested_action"]:
            st.markdown(f"➜ _{md(r['suggested_action'])}_")
        st.markdown(f"[Open original]({r['canonical_url']})")

        buttons = BUTTONS.get(r["post_type"], [READ, DISMISS])
        if done:
            item = kitems.get(sid)
            labels = [f"Added to Knowledge: {', '.join(t['name'] for t in item['topics'])}" if a == "knowledge_add" and item
                      else action_label(a) for a in done]
            st.success(" · ".join(labels))
            if "send_postpilot" in done:
                with service.transaction() as _c:
                    open_postpilot_button(_c, sid, f"pp_{sid}")   # new tab; the idea is pre-filled
            if item:
                if item["topics"][0]["id"] == ks.UNSORTED_ID:
                    st.caption("Unsorted: it stays out of every export until it has a topic.")
                key = f"kt_after_{sid}"
                st.multiselect("Topics", list(topic_choices), key=key, disabled=item["state"] == "incorporated",
                               default=[t["name"] for t in item["topics"] if t["id"] != ks.UNSORTED_ID],
                               on_change=do_change_topics, args=(sid, key, topic_choices))
            # A post idea can still take the other independent action.
            extra = [b for b in buttons if b[1] in INDEPENDENT and b[1] not in done] if set(done) <= INDEPENDENT else []
            cols = st.columns(len(extra) + 1)
            for col, (label, action, dest) in zip(cols, extra):
                col.button(label, key=f"{sid}_{action}", on_click=do_action, args=(sid, action, dest),
                           width="stretch")
            cols[-1].button("Move back", key=f"{sid}_back", on_click=do_move_back, args=(sid,),
                            width="stretch")
        else:
            if r["post_type"] == "post_idea":
                with service.transaction() as _c:
                    open_postpilot_button(_c, sid, f"pp_{sid}")   # also available before Send to PostPilot
            if any(b[1] == "knowledge_add" for b in buttons):
                st.multiselect("Topics for Knowledge (optional: leave empty and ContentPilot suggests them)",
                               list(topic_choices), key=f"ktopics_{sid}")
            cols = st.columns(len(buttons))
            for col, (label, action, dest) in zip(cols, buttons):
                col.button(label, key=f"{sid}_{action}", on_click=do_action, args=(sid, action, dest),
                           type="primary" if action not in ("read", "dismiss") else "secondary",
                           width="stretch")


for item in items:
    render_row(item)
