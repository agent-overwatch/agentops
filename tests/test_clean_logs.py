"""clean_logs: which raw logs are old enough to go, and deleting only those."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import clean_logs  # noqa: E402

OLD = 31 * 86400      # a month and a day, well past the default of 30


def _write(path, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def _logs(tmp_path):
    """A logs folder under tmp_path: old, new, usage, a report, a lock and a subfolder."""
    now = time.time()
    logs = tmp_path / "logs"
    old, new = now - OLD, now - 60
    names = {"old.jsonl": old, "also-old.jsonl": old, "new.jsonl": new,
             "usage.jsonl": old, "report.md": old, "watch.lock": old}
    for name, mtime in names.items():
        _write(logs / name, mtime)
    _write(logs / "ready" / "old.jsonl", old)
    return logs, now


def test_old_logs_chooses_only_old_raw_logs_and_sorts_them(tmp_path):
    logs, now = _logs(tmp_path)
    chosen = clean_logs.old_logs(str(logs), 30, now)
    assert [os.path.basename(path) for path, _ in chosen] == ["also-old.jsonl", "old.jsonl"]
    assert chosen == sorted(chosen)


def test_without_delete_nothing_is_removed(tmp_path, monkeypatch, capsys):
    logs, _ = _logs(tmp_path)
    monkeypatch.setattr(clean_logs, "LOG", str(logs))
    monkeypatch.setattr(sys, "argv", ["clean_logs.py"])
    clean_logs.main()
    assert (logs / "old.jsonl").exists() and (logs / "also-old.jsonl").exists()
    assert "2 file(s)" in capsys.readouterr().out


def test_old_files_go_and_the_rest_is_kept(tmp_path, monkeypatch):
    logs, _ = _logs(tmp_path)
    monkeypatch.setattr(clean_logs, "LOG", str(logs))
    monkeypatch.setattr(sys, "argv", ["clean_logs.py", "--days", "30", "--delete"])
    assert clean_logs.main() == 0
    assert not (logs / "old.jsonl").exists() and not (logs / "also-old.jsonl").exists()
    for kept in ("new.jsonl", "usage.jsonl", "report.md", "watch.lock", "ready/old.jsonl"):
        assert (logs / kept).exists()


def test_days_below_seven_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(clean_logs, "LOG", str(tmp_path / "logs"))
    monkeypatch.setattr(sys, "argv", ["clean_logs.py", "--days", "6"])
    with pytest.raises(SystemExit):
        clean_logs.main()


def test_a_file_that_cannot_be_deleted_is_reported_and_the_rest_goes_on(tmp_path, monkeypatch, capsys):
    logs, _ = _logs(tmp_path)
    real_remove = os.remove

    def remove(path):
        if path.endswith("also-old.jsonl"):
            raise PermissionError("locked")
        real_remove(path)

    monkeypatch.setattr(clean_logs, "LOG", str(logs))
    monkeypatch.setattr(clean_logs.os, "remove", remove)
    monkeypatch.setattr(sys, "argv", ["clean_logs.py", "--delete"])
    assert clean_logs.main() == 1
    assert not (logs / "old.jsonl").exists()
    assert (logs / "also-old.jsonl").exists()
    assert "could not delete" in capsys.readouterr().err
