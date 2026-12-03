"""Start a test run: python tests/new_run.py r2

Prepares testdata/docs with the current skill, creates tests/runs/<name>/, and records a fingerprint
of the prepared store. grade.py refuses to grade a run whose fingerprint no longer matches the
store (chunk IDs may have shifted, so its citations would be checked against the wrong text).
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "testdata" / "docs" / ".docqa"
RUNS = ROOT / "tests" / "runs"


def fingerprint(store: Path = STORE) -> str:
    h = hashlib.sha1()
    for f in sorted((store / "chunks").glob("*.jsonl")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    name = sys.argv[1]
    subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "skill" / "docqa" / "scripts" / "prepare.py"),
                    str(ROOT / "testdata" / "docs")], check=True)
    run = RUNS / name
    if run.exists() and any(run.glob("*.md")):
        print(f"error: {run} already has answers")
        return 1
    run.mkdir(parents=True, exist_ok=True)
    (run / "store.json").write_text(json.dumps({"fingerprint": fingerprint()}), encoding="utf-8")
    print(f"run folder: {run}\nfingerprint: {fingerprint()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
