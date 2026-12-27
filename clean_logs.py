"""Remove old raw run logs from logs/, so the folder does not grow without limit.

    python clean_logs.py [--days 30]              # lists what could go and its total size; deletes nothing
    python clean_logs.py [--days 30] --delete

Only files directly in logs/ that end in .jsonl and were last changed more than --days days ago are chosen.
usage.jsonl, everything that is not .jsonl (reports, answers, notes, watch.lock) and every subfolder such as
logs/ready are always kept. Links are not followed. A file that cannot be deleted is reported and the rest goes
on; the exit code is then 1.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "logs")
KEEP = "usage.jsonl"
MIN_DAYS = 7


def old_logs(folder, days, now):
    """The (path, bytes) of the raw logs in `folder` older than `days`, sorted; nothing is deleted."""
    cutoff = now - days * 86400
    out = []
    try:
        entries = os.scandir(folder)
    except OSError:
        return out
    with entries:
        for entry in entries:
            if entry.name == KEEP or not entry.name.endswith(".jsonl"):
                continue
            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if info.st_mtime < cutoff:
                out.append((entry.path, info.st_size))
    return sorted(out)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Remove old raw run logs from logs/")
    ap.add_argument("--days", type=int, default=30, help="older than this many days (at least 7)")
    ap.add_argument("--delete", action="store_true", help="delete them; without it only list")
    a = ap.parse_args()
    if a.days < MIN_DAYS:
        ap.error(f"--days must be at least {MIN_DAYS}")
    selected = old_logs(LOG, a.days, time.time())
    total = sum(size for _, size in selected)
    for path, size in selected:
        print(f"{path}  {size:,} bytes")
    print(f"{len(selected)} file(s), {total:,} bytes (about {total / 1_000_000:.1f} MB)")
    status = 0
    if a.delete:
        for path, _ in selected:
            try:
                os.remove(path)
            except OSError as exc:
                print(f"could not delete {path}: {exc}", file=sys.stderr)
                status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
