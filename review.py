"""Cheap intermediate review of a worktree's diff: python review.py --worktree PATH [--base main]"""
import argparse, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--worktree", required=True)
ap.add_argument("--base", default="main")
ap.add_argument("--quiet", action="store_true", help="print only the cost and the path of the review")
a = ap.parse_args()
wt = os.path.abspath(a.worktree)
diff = subprocess.run(["git", "-C", wt, "diff", "--merge-base", a.base], capture_output=True, check=True).stdout
new = subprocess.run(["git", "-C", wt, "ls-files", "--others", "--exclude-standard"], capture_output=True,
                     text=True, check=True).stdout.split()
if not diff and not new:
    sys.exit("nothing to review")
os.makedirs(os.path.join(wt, ".agentops"), exist_ok=True)
with open(os.path.join(wt, ".agentops", "change.diff"), "wb") as f:
    f.write(diff + "".join(f"\nNew file, not in the diff: {p}" for p in new).encode())
out = os.path.join(wt, "REVIEW.md")
if os.path.exists(out):
    sys.exit(f"{out} already exists; move it first")
# run_worker's gate expects a coding task, so its exit code means nothing here: REVIEW.md is the result.
run = subprocess.run([sys.executable, os.path.join(HERE, "run_worker.py"), "--worktree", wt, "--no-ponytail",
                      "--task", os.path.join(HERE, "templates", "review.md"), "--tier", "review", "--timeout", "900"],
                     capture_output=True, text=True, encoding="utf-8", errors="replace")
print("\n".join(l for l in run.stdout.splitlines() if "total cost" in l))
if not os.path.exists(out):
    sys.exit("no review written:\n" + run.stdout[-1500:])
dest = os.path.join(wt, ".agentops", "REVIEW.md")   # hidden from git, so it can't be committed
os.replace(out, dest)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
print(f"review: {dest}" if a.quiet else open(dest, encoding="utf-8", errors="replace").read())
