"""Start a test run: python tests/new_run.py r2 [--set paraphrase]

Prepares the test set's documents with the current skill, creates tests/runs/<name>/, and records a
fingerprint of the prepared store plus the set name. grade.py refuses to grade a run whose
fingerprint no longer matches the store (chunk IDs may have shifted, so its citations would be
checked against the wrong text).
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "testdata" / "docs" / ".docqa"
RUNS = ROOT / "tests" / "runs"
# test sets: name -> (documents folder, questions file)
SETS = {"main": (ROOT / "testdata" / "docs", ROOT / "tests" / "questions.json"),
        "paraphrase": (ROOT / "testdata" / "paradocs", ROOT / "tests" / "paraphrase.json")}


def fingerprint(store: Path = STORE) -> str:
    h = hashlib.sha1()
    for f in sorted((store / "chunks").glob("*.jsonl")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def set_from_args(args: list[str]) -> str:
    """Remove '--set NAME' from args and return NAME (default 'main')."""
    if "--set" not in args:
        return "main"
    i = args.index("--set")
    name = args[i + 1] if i + 1 < len(args) else ""
    del args[i:i + 2]
    if name not in SETS:
        sys.exit(f"error: unknown test set {name!r}; choose from {sorted(SETS)}")
    return name


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    test_set = set_from_args(args)
    if not args:
        sys.exit("usage: python tests/new_run.py <run name> [--set main|paraphrase]")
    name = args[0]
    docs = SETS[test_set][0]
    store = docs / ".docqa"
    subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "skill" / "docqa" / "scripts" / "prepare.py"),
                    str(docs)], check=True)
    run = RUNS / name
    if run.exists() and any(run.glob("*.md")):
        print(f"error: {run} already has answers")
        return 1
    run.mkdir(parents=True, exist_ok=True)
    (run / "store.json").write_text(json.dumps({"fingerprint": fingerprint(store), "set": test_set}),
                                    encoding="utf-8")
    print(f"run folder: {run}\ntest set: {test_set}\nfingerprint: {fingerprint(store)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
