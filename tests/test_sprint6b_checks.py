"""Sprint 6b: quick notes live in 'New, not yet reviewed'; an import or bulk run folds them and empties the list."""
from contentpilot.copilot import knowledge as kn

NAMES = {2: "Tools"}


def doc_with(new=(), est=()):
    d = kn.new_doc([(2, "Tools")], rev=1)
    d.sections[2].parts[kn.NEW_PART] = list(new)
    d.sections[2].parts["Established"] = list(est)
    return d


def b(text, ids, day="2026-11-20"):
    return kn.Bullet(text, day, list(ids))


def check(current, returned, *, batch=(), allow_new=False, touched=(2,)):
    return kn.check_returned(current, returned, touched=set(touched), batch_ids=set(batch), known_ids={1, 2, 3},
                             topic_names=NAMES, allow_new=allow_new)


def test_folding_new_notes_into_the_parts_passes_with_no_warning():
    cur = doc_with(new=[b("Note about one", [1])])
    ret = doc_with(est=[b("Folded: one and more", [1, 2])])
    rep = check(cur, ret, batch=[2])
    assert rep.ok and rep.warnings == []


def test_dropping_a_new_note_without_citing_it_elsewhere_is_an_error():
    cur = doc_with(new=[b("Note about one", [1])])
    rep = check(cur, doc_with(est=[b("Something else", [2])]), batch=[2])
    assert any("[P1] was cited before and is now neither cited nor in a removed note" in e for e in rep.errors)


def test_a_returned_section_that_leaves_new_notes_in_place_draws_a_warning_unless_quick_notes_allow_it():
    cur = doc_with(new=[b("Note about one", [1])])
    ret = doc_with(new=[b("Note about one", [1])], est=[b("Two", [2])])
    assert any("still has points" in w for w in check(cur, ret, batch=[2]).warnings)
    assert not any("still has points" in w for w in check(cur, ret, batch=[2], allow_new=True).warnings)


def test_export_instructions_tell_claude_to_fold_new_notes():
    t = " ".join(kn.INSTRUCTIONS.split())
    assert "fold each into the right part above" in t and "then leave that list empty" in t
