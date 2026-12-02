"""Sprint 6b: Update now (cheap) and Run batch (strong model). Fake models only; no network, no spend."""
import json
import re

import pytest

from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import knowledge_update as ku
from contentpilot.copilot import service, spend
from contentpilot.copilot.rules import DAY

NOW = 1_800_000_000
JINA = ("Title: {title}\n\nURL Source: https://www.linkedin.com/feed/update/{n}\n\nPublished Time: 2026-11-20T10:00:00.000Z\n\n"
        "Markdown Content:\n## {author}’s Post\n\n{body}")
INC, ROAD = "Incident management and postmortems", "Roadmap prioritization frameworks"


@pytest.fixture()
def conn():
    from contentpilot import db
    c = db.get_connection()
    for i in range(1, 9):
        c.execute("INSERT INTO authors (id, name) VALUES (?, ?)", (i, f"Author {i}"))
        c.execute("INSERT INTO sources (id, source_type, canonical_url, title, author_id, raw_text, published_at, saved_at, fetched_at) "
                  "VALUES (?, 'linkedin', ?, ?, ?, ?, ?, ?, ?)",
                  (i, f"https://li/{i}", f"Post number {i} on a topic", i,
                   JINA.format(title=f"Post {i}", n=i, author=f"Author {i}", body=f"Body of post {i}. " * 5),
                   NOW - 30 * DAY, NOW - 5 * DAY, NOW - 5 * DAY))
        c.execute("INSERT INTO post_state (source_id, post_type, status, summary, due_at) VALUES (?, 'learning', 'open', ?, ?)",
                  (i, f"Summary of post {i} here", NOW))
    c.commit()
    ks.ensure_topics(c, NOW)
    c.commit()
    yield c
    c.close()


def tid(conn, name):
    return {t["name"]: t["id"] for t in ks.list_topics(conn)}[name]


def pend(conn, sid, name=INC):
    ks.add_to_knowledge(conn, sid, [tid(conn, name)], now=NOW)
    conn.commit()


# --- fake models ---------------------------------------------------------------------------------------------

class QuickLLM:
    """Cheap model. answers: {post id: dict}. Anything missing is a plain note."""
    def __init__(self, answers=None, cost=0.0003, fail=()):
        self.answers, self.cost, self.fail, self.calls = answers or {}, cost, set(fail), []

    def __call__(self, system, user):
        sid = int(re.search(r'<post id="P(\d+)"', user).group(1))
        self.calls.append(sid)
        if sid in self.fail:
            raise RuntimeError("network down")
        ans = self.answers.get(sid, {"verdict": "note", "bullets": [f"Note one about post {sid}", f"Note two about post {sid}"]})
        return json.dumps(ans), {"cost": self.cost}


class SectionLLM:
    """Strong model. For the one section in the prompt it returns a whole valid file: folds any New notes into
    Established, adds one point per post (or excludes it), and leaves New empty. rules: {post id: 'exclude:why'}."""
    def __init__(self, rules=None, cost=0.02, fail_on_call=None, shrink=False, extra=None, garbage=False):
        self.rules, self.cost, self.fail_on_call, self.shrink, self.extra, self.garbage = rules or {}, cost, fail_on_call, shrink, extra, garbage
        self.calls, self.prompts = 0, []

    def __call__(self, system, user):
        self.calls += 1
        self.prompts.append(user)
        if self.fail_on_call == self.calls:
            raise RuntimeError("API error 500")
        if self.garbage:
            return "I could not do that.", {"cost": self.cost}
        block = user.split("# Sections to update\n", 1)[1].split("# All sections", 1)[0]
        sec = kn.parse("<!-- cp-doc rev=0 export=none -->\n" + block.strip() + "\n").sections
        (tid_, section), = sec.items()
        posts = re.findall(r'<post id="P(\d+)"[^>]*>', user)
        section.parts["Established"] += section.parts[kn.NEW_PART]
        section.parts[kn.NEW_PART] = []
        for p in map(int, posts):
            rule = self.rules.get(p, "keep")
            if rule.startswith("exclude:"):
                section.excluded.append((p, rule.split(":", 1)[1]))
            else:
                section.parts["Established"].append(kn.Bullet(f"Point from post {p}", "2026-11-20", [p]))
        if self.shrink:                                   # everything cited stays cited, but in one short point
            ids = sorted(section.cited())
            section.parts = {k: [] for k in kn.PARTS}
            if ids:
                section.parts["Established"] = [kn.Bullet("Merged", "2026-11-20", ids)]
        if self.extra:
            self.extra(section)
        out = kn.Doc(0, None, {tid_: section}).render()
        return out, {"cost": self.cost}


def doc_parts(conn, topic):
    return {k: [b.line() for b in v] for k, v in ks.get_doc(conn).sections[topic].parts.items()}


def revs(conn):
    return conn.execute("SELECT revision FROM knowledge_doc").fetchone()[0], conn.execute("SELECT COUNT(*) FROM knowledge_backups").fetchone()[0]


# === Update now (cheap) ===========================================================================================

def test_quick_notes_land_only_in_new_posts_stay_pending_and_are_not_noted_twice(conn):
    inc, road = tid(conn, INC), tid(conn, ROAD)
    pend(conn, 1, INC)
    pend(conn, 2, ROAD)
    before = ks.get_doc(conn)
    llm = QuickLLM()
    res = ku.quick_update(conn, llm=llm, now=NOW)
    conn.commit()
    assert (res["noted"], res["excluded"], res["revision"]) == (2, 0, 1) and sorted(llm.calls) == [1, 2]
    after = ks.get_doc(conn)
    for t in (inc, road):
        for part in kn.PARTS:
            if part != kn.NEW_PART:
                assert [b.line() for b in after.sections[t].parts[part]] == [b.line() for b in before.sections[t].parts[part]]
    new = after.sections[inc].parts[kn.NEW_PART]
    assert [b.ids for b in new] == [[1], [1]] and all(b.line().endswith("[P1]") and "single source" in b.line() for b in new)
    assert ks.get_item(conn, 1)["state"] == "pending" and ks.get_item(conn, 1)["noted_in_rev"] == 1
    assert {p["source_id"] for p in ks.pending_batch(conn)} == {1, 2}                   # still in the batch
    assert revs(conn) == (1, 1)                                                          # one revision, one backup
    again = ku.quick_update(conn, llm=llm, now=NOW + 1)                                  # same posts: nothing to do
    assert again["noted"] == 0 and again["skipped_already_noted"] == [1, 2] and len(llm.calls) == 2
    assert revs(conn) == (1, 1)


def test_quick_update_can_only_touch_new_enforced_in_code(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    cur = ks.get_doc(conn)
    bad = kn.parse(cur.render())
    bad.sections[inc].parts["Established"].append(kn.Bullet("sneaky", "2026-11-20", [1]))
    with pytest.raises(RuntimeError, match="Established"):
        ku._assert_new_only(cur, bad, {inc})
    other = kn.parse(cur.render())
    other.sections[tid(conn, ROAD)].parts[kn.NEW_PART].append(kn.Bullet("elsewhere", "2026-11-20", [1]))
    with pytest.raises(RuntimeError, match="not given"):
        ku._assert_new_only(cur, other, {inc})
    ok = kn.parse(cur.render())
    ok.sections[inc].parts[kn.NEW_PART].append(kn.Bullet("fine", "2026-11-20", [1]))
    ku._assert_new_only(cur, ok, {inc})


def test_quick_update_excludes_promotional_posts_with_a_reason_and_dedupes_for_free(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    pend(conn, 2)
    llm = QuickLLM({2: {"verdict": "exclude", "reason": "promotes a vendor platform"}})
    res = ku.quick_update(conn, llm=llm, now=NOW)
    conn.commit()
    assert (res["noted"], res["excluded"]) == (1, 1)
    item = ks.get_item(conn, 2)
    assert item["state"] == "excluded" and item["exclusion_reason"] == "promotes a vendor platform" and item["excluded_in_rev"] == 1
    assert ks.get_doc(conn).sections[inc].excluded == [(2, "promotes a vendor platform")]
    # the same text saved twice: the second is excluded without a model call
    conn.execute("UPDATE sources SET raw_text = (SELECT raw_text FROM sources WHERE id = 3) WHERE id = 4")
    pend(conn, 3)
    pend(conn, 4)
    llm2 = QuickLLM()
    res = ku.quick_update(conn, llm=llm2, now=NOW + 1)
    assert llm2.calls == [3] and ks.get_item(conn, 4)["exclusion_reason"] == "duplicate of P3"


def test_a_forced_post_cannot_be_excluded_by_the_cheap_model(conn):
    pend(conn, 1)
    conn.execute("UPDATE knowledge_items SET override = 1 WHERE source_id = 1")
    llm = QuickLLM({1: {"verdict": "exclude", "reason": "meh"}})
    res = ku.quick_update(conn, llm=llm, now=NOW)
    assert res["noted"] == 0 and 1 in res["failed"] and ks.get_doc(conn).rev == 0       # asked twice, then left alone


def test_quick_update_one_failure_does_not_stop_the_others_and_cap_stops_cleanly(conn):
    for i in (1, 2, 3):
        pend(conn, i)
    res = ku.quick_update(conn, llm=QuickLLM(fail={2}), now=NOW)
    conn.commit()
    assert res["noted"] == 2 and list(res["failed"]) == [2] and ks.get_item(conn, 2)["noted_in_rev"] is None
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('api.daily_cap_usd', '0.0005')")
    llm = QuickLLM(cost=0.0006)
    res = ku.quick_update(conn, llm=llm, now=NOW + 5)                                   # 2 is retried; one call exhausts the cap
    pend(conn, 4)
    res = ku.quick_update(conn, [4], llm=QuickLLM(), now=NOW + 6)
    assert res["stopped"] and "cap" in res["stopped"] and res["noted"] == 0


def test_quick_update_cost_is_recorded_for_the_spend_report(conn):
    pend(conn, 1)
    ku.quick_update(conn, llm=QuickLLM(cost=0.0007), now=NOW)
    conn.commit()
    row = conn.execute("SELECT COUNT(*) n, SUM(cost_usd) c FROM outputs WHERE kind = 'knowledge_quick'").fetchone()
    assert row["n"] == 1 and row["c"] == pytest.approx(0.0007)


def test_quick_notes_show_in_the_done_log_and_are_undone_by_restore(conn):
    pend(conn, 1)
    ku.quick_update(conn, llm=QuickLLM(), now=NOW)
    conn.commit()
    acts = [d for d in service.list_done(conn) if d["source_id"] == 1]
    assert acts[0]["action"] == ku.NOTED_ACTION and "Quick notes added" in acts[0]["destination"]
    assert ku.last_run(conn)["kind"] == "quick" and "Quick notes added" in ku.last_run(conn)["message"]
    ks.restore_previous(conn, NOW + 1)
    conn.commit()
    assert ks.get_doc(conn).sections[tid(conn, INC)].parts[kn.NEW_PART] == []
    assert ks.get_item(conn, 1)["noted_in_rev"] is None and ks.get_item(conn, 1)["state"] == "pending"
    again = ku.quick_update(conn, llm=QuickLLM(), now=NOW + 2)                           # can be noted again
    assert again["noted"] == 1


def test_next_import_folds_the_notes_and_nothing_is_lost(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    pend(conn, 2)
    ku.quick_update(conn, [1], llm=QuickLLM(), now=NOW)
    conn.commit()
    ex = ks.create_export(conn, NOW + 1)
    assert "### New, not yet reviewed\n- Note one about post 1" in ex["text"]            # the section carries its notes to Claude
    sec = ks.get_doc(conn).sections[inc]
    sec.parts["Established"] += [kn.Bullet("Folded: P1 and P2 together", "2026-11-20", [1, 2])]
    sec.parts[kn.NEW_PART] = []
    reply = kn.Doc(ex["base_rev"], ex["export_id"], {inc: sec}).render()
    pv = ks.preview_import(conn, reply, NOW + 2)
    assert pv.can_apply and pv.warnings == []
    ks.apply_import(conn, reply, confirmed=True, now=NOW + 2)
    conn.commit()
    assert doc_parts(conn, inc)[kn.NEW_PART] == [] and ks.get_item(conn, 1)["state"] == "incorporated"
    assert ks.get_item(conn, 1)["noted_in_rev"] is None
    # dropping the notes without citing the posts elsewhere is blocked (the old 'nothing silently lost' check)
    pend(conn, 3)
    ku.quick_update(conn, [3], llm=QuickLLM(), now=NOW + 3)
    conn.commit()
    ex = ks.create_export(conn, NOW + 4)
    sec = ks.get_doc(conn).sections[inc]
    sec.parts[kn.NEW_PART] = []
    pv = ks.preview_import(conn, kn.Doc(ex["base_rev"], ex["export_id"], {inc: sec}).render(), NOW + 5)
    assert not pv.can_apply and any("[P3]" in r for r in pv.reasons)


# === Run batch (strong model) =====================================================================================

def queue(conn, now=NOW):
    run = ku.queue_bulk(conn, now)
    conn.commit()
    return run


def test_estimate_is_shown_before_running_and_the_per_run_and_daily_caps_are_enforced(conn):
    for i in (1, 2, 3):
        pend(conn, i)
    pend(conn, 4, ROAD)
    est = ku.estimate_bulk(conn, NOW)
    assert (est["posts"], est["sections"]) == (4, 2) and est["chars_in"] > 4000 and 0 < est["est_usd"] < 0.5 and est["can_run"]
    assert est["model"] == "anthropic/claude-sonnet-5" and est["per_run_cap_usd"] == 1.0
    ks._set_setting(conn, ku.PER_RUN_CAP_KEY, "0.001")
    conn.commit()
    low = ku.estimate_bulk(conn, NOW)
    assert not low["can_run"] and "per-run cap" in low["reason"]
    with pytest.raises(ku.BulkBlocked, match="per-run cap"):
        ku.queue_bulk(conn, NOW)
    ks._set_setting(conn, ku.PER_RUN_CAP_KEY, "1.0")
    ks._set_setting(conn, spend.DAILY_CAP_KEY, "0.0001")
    conn.commit()
    assert "today's cap" in ku.estimate_bulk(conn, NOW)["reason"]
    assert conn.execute("SELECT COUNT(*) FROM knowledge_runs").fetchone()[0] == 0        # a refused start leaves no run behind


def test_a_clean_bulk_run_applies_itself_bumps_the_revision_once_and_marks_exactly_the_sent_posts(conn):
    inc, road = tid(conn, INC), tid(conn, ROAD)
    for i in (1, 2):
        pend(conn, i)
    pend(conn, 3, ROAD)
    run = queue(conn)
    pend(conn, 4)                                                                       # arrives after the run started
    llm = SectionLLM(rules={2: "exclude:promotes a vendor platform"})
    res = ku.run_next_queued(conn, llm, NOW + 1)
    assert res["state"] == "applied" and res["applied_rev"] == 1 and llm.calls == 2
    assert res["message"] == "Bulk run: 3 posts, 2 sections, $0.04" and res["cost_usd"] == pytest.approx(0.04)
    assert revs(conn) == (1, 1)
    states = {i: ks.get_item(conn, i)["state"] for i in (1, 2, 3, 4)}
    assert states == {1: "incorporated", 2: "excluded", 3: "incorporated", 4: "pending"}
    assert {p["source_id"] for p in ks.pending_batch(conn)} == {4}
    assert ks.get_doc(conn).sections[inc].excluded == [(2, "promotes a vendor platform")]
    assert ks.prep_retired(conn)                                                         # Prep retires after the first bulk run
    prompt = llm.prompts[0]
    assert prompt.startswith(kn.INSTRUCTIONS) and "no web access" in prompt             # the same instructions text as the export
    assert 'id="P4"' not in "".join(llm.prompts) and "# All sections" in prompt
    assert conn.execute("SELECT SUM(cost_usd) FROM outputs WHERE kind = 'knowledge_bulk'").fetchone()[0] == pytest.approx(0.04)
    done = [d for d in service.list_done(conn) if d["source_id"] == 1]
    assert done[0]["action"] == ks.INCORPORATED_ACTION
    assert ku.last_run(conn)["state"] == "applied"


def test_a_post_in_two_topics_is_sent_in_both_section_calls_and_each_call_caps_the_text(conn):
    conn.execute("UPDATE sources SET raw_text = ? WHERE id = 1", (JINA.format(title="t", n=1, author="A", body="word " * 3000),))
    ks.add_to_knowledge(conn, 1, [tid(conn, INC), tid(conn, ROAD)], now=NOW)
    conn.commit()
    queue(conn)
    llm = SectionLLM()
    ku.run_next_queued(conn, llm, NOW + 1)
    assert llm.calls == 2 and all('id="P1"' in p for p in llm.prompts)
    body = llm.prompts[0].split("<post ", 1)[1].split(">", 1)[1].split("</post>")[0]
    assert len(body.strip()) <= kn.POST_CHAR_CAP and "[text cut at 3,000 characters]" in body
    assert ks.get_item(conn, 1)["state"] == "incorporated"


def test_a_warning_waits_for_confirmation_then_applies_and_declining_changes_nothing(conn):
    inc = tid(conn, INC)
    for i in (1, 2, 3, 4):                                                                # a long section, so shrinking it warns
        pend(conn, i)
    first = SectionLLM(extra=lambda s: s.parts["Established"].extend(
        kn.Bullet("Long point number %d " % n + "x" * 120, "2026-11-20", [1]) for n in range(6)))
    queue(conn)
    ku.run_next_queued(conn, first, NOW + 1)
    assert ks.get_doc(conn).rev == 1
    for i in (5, 6):
        pend(conn, i)
    queue(conn, NOW + 2)
    before = (ks._doc_row(conn)["text"], revs(conn))
    res = ku.run_next_queued(conn, SectionLLM(shrink=True, rules={5: "exclude:x", 6: "exclude:y"}), NOW + 3)
    assert res["state"] == "waiting" and "much shorter" in res["message"]
    assert (ks._doc_row(conn)["text"], revs(conn)) == before and ks.get_item(conn, 5)["state"] == "pending"
    pv = ku.waiting_preview(conn, res["id"], NOW + 4)
    assert pv.can_apply and pv.diffs[inc].removed                                         # the section-by-section diff
    ku.decline_bulk(conn, res["id"], NOW + 4)
    conn.commit()
    assert (ks._doc_row(conn)["text"], revs(conn)) == before and ks.get_item(conn, 5)["state"] == "pending"
    assert ku.get_run(conn, res["id"])["state"] == "declined" and ku.active_run(conn, NOW + 5) is None
    queue(conn, NOW + 6)                                                                  # run again, this time confirm
    res = ku.run_next_queued(conn, SectionLLM(shrink=True, rules={5: "exclude:x", 6: "exclude:y"}), NOW + 7)
    assert res["state"] == "waiting"
    out = ku.confirm_bulk(conn, res["id"], NOW + 8)
    conn.commit()
    assert out["revision"] == 2 and ks.get_item(conn, 5)["state"] == "excluded" and ku.get_run(conn, res["id"])["state"] == "applied"
    assert ku.get_run(conn, res["id"])["message"].startswith("Bulk run: 2 posts, 1 sections")


@pytest.mark.parametrize("name", ["api_error", "garbage", "cap", "per_run_cap", "claims_verified"])
def test_any_failure_leaves_the_document_the_batch_and_post_states_as_they_were(conn, name):
    for i in (1, 2):
        pend(conn, i)
    pend(conn, 3, ROAD)
    if name == "per_run_cap":
        ks._set_setting(conn, ku.PER_RUN_CAP_KEY, "0.03")
    conn.commit()
    queue(conn)
    snapshot = lambda: (ks._doc_row(conn)["text"], revs(conn),
                        [(r["source_id"], r["state"], r["noted_in_rev"]) for r in conn.execute("SELECT * FROM knowledge_items ORDER BY 1")],
                        [p["source_id"] for p in ks.pending_batch(conn)])
    before = snapshot()
    if name == "api_error":
        llm = SectionLLM(fail_on_call=2)                                                  # the second section fails
    elif name == "garbage":
        llm = SectionLLM(garbage=True)
    elif name == "per_run_cap":
        llm = SectionLLM(cost=0.04)                                                       # the first call alone passes the cap
    elif name == "claims_verified":
        llm = SectionLLM(extra=lambda s: s.parts["Time-sensitive"].append(kn.Bullet("Alpha costs $1", "2026-11-20", [1]) if False else
                                                                          kn.Bullet("Alpha costs $1", "2026-11-20", [3], verified="2026-12-01")))
    else:
        ks._set_setting(conn, spend.DAILY_CAP_KEY, "0.03")
        conn.commit()
        llm = SectionLLM(cost=0.04)
    run = ku.run_next_queued(conn, llm, NOW + 1)
    assert run["state"] == "failed" and run["message"].startswith("Bulk run failed")
    assert snapshot() == before
    assert ku.active_run(conn, NOW + 2) is None                                           # the lock is released
    if name in ("api_error", "cap", "per_run_cap"):
        assert run["cost_usd"] > 0                                                        # what was spent is recorded
    shown = [r for r in ku.list_runs(conn) if r["state"] == "failed"]
    assert shown and "failed" in shown[0]["message"]


def test_one_bulk_run_at_a_time(conn):
    pend(conn, 1)
    first = queue(conn)
    with pytest.raises(ku.BulkBlocked, match="already running"):
        ku.queue_bulk(conn, NOW + 1)
    assert ku.active_run(conn, NOW + 1)["id"] == first["id"]
    assert ku.expire_stale_runs(conn, NOW + ku.LOCK_SECONDS + 5) == 1                     # a crashed worker does not block forever
    assert ku.get_run(conn, first["id"])["state"] == "failed"
    assert ku.queue_bulk(conn, NOW + ku.LOCK_SECONDS + 6)["state"] == "queued"


def test_a_document_that_moved_on_during_the_run_is_refused_not_overwritten(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    pend(conn, 2, ROAD)
    queue(conn)
    sneaky = SectionLLM()

    def moved(system, user):                                                              # another update lands between the calls
        out = sneaky(system, user)
        if sneaky.calls == 1:
            other = ks.get_doc(conn)
            other.rev += 1
            ks._store_doc(conn, other, NOW)
            conn.commit()
        return out

    run = ku.run_next_queued(conn, moved, NOW + 1)
    assert run["state"] == "failed" and "moved on" in run["message"]
    assert ks.get_doc(conn).rev == 1 and ks.get_item(conn, 1)["state"] == "pending" and ks.get_item(conn, 2)["state"] == "pending"
    assert inc and revs(conn)[1] == 0


def test_bulk_run_folds_new_notes_and_keeps_every_citation(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    pend(conn, 2)
    ku.quick_update(conn, [1], llm=QuickLLM(), now=NOW)
    conn.commit()
    assert len(ks.get_doc(conn).sections[inc].parts[kn.NEW_PART]) == 2
    queue(conn, NOW + 1)
    res = ku.run_next_queued(conn, SectionLLM(), NOW + 2)
    assert res["state"] == "applied"
    parts = doc_parts(conn, inc)
    assert parts[kn.NEW_PART] == [] and any("[P1]" in b for b in parts["Established"]) and any("[P2]" in b for b in parts["Established"])
    assert {1, 2} <= ks.get_doc(conn).cited() and ks.find_orphans(conn, ks.get_doc(conn)) == []


def test_restore_works_after_a_bulk_run_including_two_restores_in_a_row(conn):
    inc = tid(conn, INC)
    pend(conn, 1)
    queue(conn)
    ku.run_next_queued(conn, SectionLLM(), NOW + 1)
    pend(conn, 2)
    queue(conn, NOW + 2)
    ku.run_next_queued(conn, SectionLLM(), NOW + 3)
    assert ks.get_doc(conn).sections[inc].cited() == {1, 2}
    assert ks.restore_previous(conn, NOW + 4)["posts_back_to_pending"] == 1
    conn.commit()
    assert ks.get_doc(conn).sections[inc].cited() == {1} and ks.get_item(conn, 2)["state"] == "pending"
    second = ks.restore_previous(conn, NOW + 5)                                           # the chained-restore fix still holds
    conn.commit()
    assert second["posts_back_to_pending"] == 1 and ks.get_doc(conn).sections[inc].cited() == set()
    assert ks.find_orphans(conn, ks.get_doc(conn)) == []
    assert sorted(p["source_id"] for p in ks.pending_batch(conn)) == [1, 2]


def test_settings_round_trip_with_defaults_and_validation(conn):
    s = ku.get_settings(conn)
    assert (s["per_run_cap_usd"], s["quick_notes_cheap"], s["outdated_days"]) == (1.0, True, 90)
    assert s["strong_model"] == "anthropic/claude-sonnet-5"
    ku.save_settings(conn, outdated_days=60, per_run_cap_usd=0.5, strong_model="x/y", quick_notes_cheap=False)
    s = ku.get_settings(conn)
    assert (s["per_run_cap_usd"], s["quick_notes_cheap"], s["outdated_days"], s["strong_model"]) == (0.5, False, 60, "x/y")
    with pytest.raises(ValueError):
        ku.save_settings(conn, outdated_days=0, per_run_cap_usd=1, strong_model="m", quick_notes_cheap=True)
    with pytest.raises(ValueError):
        ku.save_settings(conn, outdated_days=5, per_run_cap_usd=-1, strong_model="m", quick_notes_cheap=True)
