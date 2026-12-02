"""Sprint 7a-3: 7 daily + 4 weekly gzipped copies, the 500 MB cap, one journal line, download, restore check, free disk."""
import gzip
import os
import sqlite3
from datetime import datetime

from contentpilot import backup as bk
from contentpilot import db
from scripts import backup_db, restore_check


def make_live(path):
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (x)")
    c.execute("INSERT INTO t VALUES (7)")
    c.commit()
    return c


def fake_copies(dest, stamps, size=10):
    paths = []
    for s in stamps:
        p = dest / f"contentpilot-{s}.sqlite3.gz"
        p.write_bytes(b"x" * size)
        paths.append(str(p))
    return paths


def ts(y, m, d):
    return f"{y}{m:02d}{d:02d}-033000"


def test_nightly_backup_is_gzipped_valid_and_logs_one_line(tmp_path, capsys):
    src = tmp_path / "live.sqlite3"
    c = make_live(src)
    assert backup_db.main(["--src", str(src), "--dest", str(tmp_path / "b")]) == 0
    c.close()
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith("backup ok, ") and "1 kept, folder" in out[0] and "MB" in out[0]
    (gz,) = os.listdir(tmp_path / "b")
    assert gz.endswith(".sqlite3.gz")
    raw = tmp_path / "x.sqlite3"
    raw.write_bytes(gzip.decompress((tmp_path / "b" / gz).read_bytes()))
    assert sqlite3.connect(raw).execute("SELECT x FROM t").fetchone()[0] == 7


def test_a_failed_backup_is_loud(tmp_path, capsys):
    assert backup_db.main(["--src", str(tmp_path / "missing.sqlite3"), "--dest", str(tmp_path / "b")]) == 1
    assert "backup FAILED" in capsys.readouterr().err


def test_retention_keeps_seven_daily_and_four_weekly_sundays(tmp_path):
    # One copy per night for 45 nights from 2026-11-01 (a Sunday).
    stamps = []
    for n in range(45):
        d = datetime.fromordinal(datetime(2026, 11, 1).toordinal() + n)
        stamps.append(ts(d.year, d.month, d.day))
    paths = fake_copies(tmp_path, stamps)
    res = bk.apply_retention(str(tmp_path))
    left = sorted(os.listdir(tmp_path))
    days = [f[len("contentpilot-"):len("contentpilot-") + 8] for f in left]
    last7 = [s[:8] for s in stamps[-7:]]
    sundays = [s[:8] for s in stamps if datetime.strptime(s[:8], "%Y%m%d").weekday() == 6][-4:]
    expected = sorted(set(last7) | set(sundays))
    assert days == expected and 8 <= len(left) <= 11
    assert res["kept"] == len(left) and len(res["removed"]) == 45 - len(left)
    assert os.path.exists(paths[-1])                                         # the newest is always there


def test_two_backups_on_one_day_keep_only_the_newer(tmp_path):
    fake_copies(tmp_path, ["20261201-033000", "20261201-120000", "20261202-033000"])
    bk.apply_retention(str(tmp_path))
    assert sorted(os.listdir(tmp_path)) == ["contentpilot-20261201-120000.sqlite3.gz", "contentpilot-20261202-033000.sqlite3.gz"]


def test_size_cap_removes_oldest_weekly_copies_first_and_never_the_newest(tmp_path):
    stamps = [ts(2026, 11, 8), ts(2026, 11, 15), ts(2026, 11, 22)]             # three Sundays, older than 7 days
    stamps += [ts(2026, 11, d) for d in (26, 27, 28, 29, 30)] + [ts(2026, 12, 1), ts(2026, 12, 2)]
    fake_copies(tmp_path, stamps, size=100)
    res = bk.apply_retention(str(tmp_path), cap_bytes=900)
    assert [os.path.basename(p) for p in res["cap_removed"]] == [f"contentpilot-{ts(2026, 11, 8)}.sqlite3.gz"]
    assert bk.folder_bytes(str(tmp_path)) <= 900
    assert "size cap reached" in bk.journal_line({**res, "size": 100})
    bk.apply_retention(str(tmp_path), cap_bytes=1)                              # absurd cap: only the newest stays
    assert os.listdir(tmp_path) == [f"contentpilot-{ts(2026, 12, 2)}.sqlite3.gz"]


def test_files_that_are_not_backups_are_ignored(tmp_path):
    (tmp_path / "readme.txt").write_text("hi")
    (tmp_path / "contentpilot-latest.sqlite3").write_text("hi")
    fake_copies(tmp_path, [ts(2026, 12, 2)])
    bk.apply_retention(str(tmp_path))
    assert sorted(os.listdir(tmp_path)) == ["contentpilot-20261202-033000.sqlite3.gz", "contentpilot-latest.sqlite3", "readme.txt"]


def test_download_bytes_are_a_valid_gzipped_database_with_the_data(tmp_path):
    c = db.get_connection()
    c.execute("INSERT INTO authors (id, name) VALUES (1, 'Someone')")
    c.commit()
    data = bk.gzip_snapshot_bytes(db._DB_PATH)
    c.close()
    assert data[:2] == b"\x1f\x8b"
    p = tmp_path / "dl.sqlite3.gz"
    p.write_bytes(data)
    res = restore_check.check(str(p))
    assert res["ok"] and res["posts"] == 0
    raw = tmp_path / "dl.sqlite3"
    raw.write_bytes(gzip.decompress(data))
    assert sqlite3.connect(raw).execute("SELECT name FROM authors").fetchone()[0] == "Someone"


def test_restore_check_prints_counts_on_a_good_backup_and_fails_clearly_on_bad_ones(tmp_path, capsys):
    from contentpilot.copilot import knowledge_service as ks
    c = db.get_connection()
    ks.get_doc(c)
    c.commit()
    good = tmp_path / "good.sqlite3.gz"
    good.write_bytes(bk.gzip_snapshot_bytes(db._DB_PATH))
    c.close()
    assert restore_check.main(["--file", str(good)]) == 0
    out = capsys.readouterr().out
    assert "BACKUP GOOD" in out and "posts: 0" in out and "revision 0" in out and "knowledge items: 0" in out

    corrupt = tmp_path / "corrupt.sqlite3.gz"
    corrupt.write_bytes(good.read_bytes()[:-40])                                # truncated gzip
    assert restore_check.main(["--file", str(corrupt)]) == 1
    assert "BACKUP NOT GOOD" in capsys.readouterr().out
    junk = tmp_path / "junk.sqlite3"
    junk.write_bytes(b"this is not a database" * 200)
    r = restore_check.check(str(junk))
    assert not r["ok"] and r["problems"]
    assert not restore_check.check(str(tmp_path / "nope.gz"))["ok"]


def test_restore_check_never_writes_to_the_backup(tmp_path):
    (tmp_path / "bk").mkdir()
    p = tmp_path / "bk" / "b.sqlite3.gz"
    c = db.get_connection()
    p.write_bytes(bk.gzip_snapshot_bytes(db._DB_PATH))
    c.close()
    before = (os.path.getmtime(p), os.path.getsize(p))
    restore_check.check(str(p))
    assert (os.path.getmtime(p), os.path.getsize(p)) == before and os.listdir(tmp_path / "bk") == ["b.sqlite3.gz"]


def test_free_disk_helpers(tmp_path):
    assert bk.free_disk_bytes(str(tmp_path / "does" / "not" / "exist")) > 0
    assert bk.low_disk(str(tmp_path), threshold=10 ** 18) is True and bk.low_disk(str(tmp_path), threshold=1) is False


# --- the app: health, Home warning, Download backup buttons -------------------------------------------------------

def test_health_reports_share_target_and_free_disk():
    from fastapi.testclient import TestClient
    from contentpilot.api import app
    body = TestClient(app).get("/api/health").json()
    assert body["share_target"] is True and body["free_disk_gb"] > 0 and body["low_disk"] in (True, False)


def _page(name):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), name), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_home_warns_under_2_gb_free_and_both_pages_offer_download_backup(monkeypatch):
    monkeypatch.setattr(bk, "free_disk_bytes", lambda p: 5 * 1024 ** 3)
    at = _page("Home.py")
    assert not any("Disk space is low" in w.value for w in at.warning)
    assert any(b.proto.label.startswith("Download backup") for b in at.get("download_button"))
    monkeypatch.setattr(bk, "free_disk_bytes", lambda p: 1 * 1024 ** 3)
    at = _page("Home.py")
    assert any("Disk space is low: 1.0 GB free" in w.value for w in at.warning)
    kn = _page("pages/6_Knowledge.py")
    assert any(b.proto.label.startswith("Download backup") for b in kn.get("download_button"))
