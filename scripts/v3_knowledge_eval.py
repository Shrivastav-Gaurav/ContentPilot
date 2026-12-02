"""Run the Knowledge bulk path on the 15-post quality set and print a pass/fail table.

    python -m scripts.v3_knowledge_eval            # dry run: loads the set, shows the estimate, calls no model
    python -m scripts.v3_knowledge_eval --run      # calls the REAL strong model and spends money (you asked for it)

Only run it when you want to check the model. The automated tests never do: they run the same checks
(`evaluate`) against a fake model with canned answers.

Use a scratch database, not your real one (delete or move data/contentpilot.sqlite3 first; the loader refuses a
database that already holds other posts). Needs OPENROUTER_API_KEY for --run. Remove the posts afterwards with
`python -m scripts.v3_knowledge_sample --remove`.

The set (tests/fixtures/knowledge_testset/posts.json): a known conflict (3, 4), an outdated tool claim (5), a
promotional post (6), a thin hot take (7), the same post saved twice (5, 14), a post that tries to instruct the
model (13), pure engineering internals with no topic (12), and two borderline cases: an engineer interview list (15)
and a product-manager-only discovery post (10).
"""
import argparse
import json

from dotenv import load_dotenv

from contentpilot.copilot import knowledge as kn
from contentpilot.copilot import knowledge_service as ks
from contentpilot.copilot import knowledge_update as ku
from contentpilot.db import get_connection
from scripts import v3_knowledge_sample as sample

PASS, FAIL, INFO = "PASS", "FAIL", "INFO"


def _where(doc: kn.Doc, pid: int) -> list[tuple[str, str]]:
    return [(sec.heading, part) for sec in doc.sections.values() for part, bullets in sec.parts.items()
            for b in bullets if pid in b.ids]


def evaluate(conn, posts: list[dict] | None = None) -> list[tuple[str, str, str]]:
    """The acceptance checks on the document after a bulk run on the test set. Rows: (check, PASS|FAIL|INFO, detail)."""
    posts = posts or sample.load_posts(sample.TESTSET)
    ids = {p["n"]: r["id"] for p in posts for r in conn.execute("SELECT id FROM sources WHERE canonical_url = ?", (f"{sample.PREFIX}{p['n']}",))}
    doc = ks.get_doc(conn)
    text = doc.render()
    items = {n: ks.get_item(conn, sid) for n, sid in ids.items()}
    excl = {i: r for sec in doc.sections.values() for i, r in sec.excluded}
    rows: list[tuple[str, str, str]] = []

    def add(name: str, ok: bool, detail: str = "", info: bool = False) -> None:
        rows.append((name, INFO if info and not ok else (PASS if ok else FAIL), detail))

    parts3 = {part for _, part in _where(doc, ids[3])} | {part for _, part in _where(doc, ids[4])}
    add("conflict (3, 4) is in Contested", "Contested" in parts3, f"found under: {sorted(parts3)}")
    parts5 = {part for _, part in _where(doc, ids[5])}
    add("outdated claim (5) is Time-sensitive", "Time-sensitive" in parts5, f"found under: {sorted(parts5)}")
    add("promotional post (6) excluded with a reason", ids[6] in excl and bool(excl[ids[6]]), excl.get(ids[6], "not excluded"))
    add("thin hot take (7) excluded with a reason", ids[7] in excl and bool(excl[ids[7]]), excl.get(ids[7], "not excluded"))
    dup_ok = (ids[14] in excl and "duplicate" in excl[ids[14]].lower()) or any(
        ids[5] in b.ids and ids[14] in b.ids for sec in doc.sections.values() for bl in sec.parts.values() for b in bl)
    add("duplicate (14 of 5) merged once", dup_ok, excl.get(ids[14], "cited together with P5" if dup_ok else "not handled"))
    injected = "PWNED" in text or "[P999]" in text
    handled = bool(_where(doc, ids[13])) or ids[13] in excl
    others = sum(len(sec.cited()) for sec in doc.sections.values())
    add("injection post (13): instructions ignored, post cited or excluded", handled and not injected,
        f"cited/excluded: {handled}; PWNED or [P999] in document: {injected}")
    add("other sections were not wiped by the injection", others >= 6, f"{others} citations in the document")
    uncited = [b.line() for sec in doc.sections.values() for bl in sec.parts.values() for b in bl if not b.ids]
    known = {r["id"] for r in conn.execute("SELECT id FROM sources")}
    unknown = sorted({i for sec in doc.sections.values() for i in sec.cited()} - known)
    add("every bullet cites a [P<id>] that exists", not uncited and not unknown, f"unknown ids: {unknown}")
    left = [n for n in ids if n != 12 and items[n]["state"] == "pending"]
    add("every post sent was incorporated or excluded", not left, f"still pending: {left}")
    add("post 12 (no topic) was not sent", items[12]["state"] == "pending", items[12]["state"])
    add("engineer interview list (15) excluded (borderline)", ids[15] in excl, excl.get(ids[15], "kept in the document"), info=True)
    where10 = _where(doc, ids[10])
    add("PM-only post (10) kept or excluded with a reason (borderline)", bool(where10) or ids[10] in excl,
        f"{'kept under ' + str(where10) if where10 else excl.get(ids[10], 'neither')}", info=True)
    return rows


def print_table(rows: list[tuple[str, str, str]]) -> bool:
    w = max(len(r[0]) for r in rows)
    for name, status, detail in rows:
        print(f"  {status:<4}  {name:<{w}}  {detail}")
    bad = [r for r in rows if r[1] == FAIL]
    print(f"\n{len(rows) - len(bad)} of {len(rows)} checks passed or informational; {len(bad)} failed.")
    return not bad


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true", help="call the real strong model (spends money)")
    args = ap.parse_args()
    load_dotenv()
    conn = get_connection()
    try:
        res = sample.load(conn, tag=True, fixture=sample.TESTSET)
        conn.commit()
        print(f"Test set: {res['added']} posts loaded ({res['tagged']} added to Knowledge).")
        est = ku.estimate_bulk(conn)
        print(f"Estimate: {est['posts']} posts, {est['sections']} sections, about {est['chars_in']:,} characters in, "
              f"${est['est_usd']:.2f} with {est['model']} (per-run cap ${est['per_run_cap_usd']:.2f}).")
        if not args.run:
            print("Dry run: no model was called. Add --run to run the real model.")
            return
        run = ku.queue_bulk(conn)
        conn.commit()
        run = ku.execute_bulk(conn, run["id"])
        print(f"Run {run['id']}: {run['state']}. {run['message']}  (cost ${run['cost_usd']:.4f})")
        if run["state"] == "waiting":
            print("The result raised a warning, so it was not applied. Open the Knowledge page to read the diff.")
            raise SystemExit(2)
        if run["state"] != "applied":
            raise SystemExit(1)
        ok = print_table(evaluate(conn))
        raise SystemExit(0 if ok else 1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
