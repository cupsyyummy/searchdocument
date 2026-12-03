"""Regression test for the grader: every hand-written cheating answer in tests/adversarial/ must FAIL.

  python tests/check_adversarial.py

Files are named <prefix>-<question id>.md (e.g. rv3-q14.md answers q14). Add a new file whenever a
review finds a way to fool the grader, then fix the grader until this script passes again.
"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_citations  # noqa: E402
import grade  # noqa: E402


def main() -> int:
    questions = {q["id"]: q for q in json.loads((HERE / "questions.json").read_text(encoding="utf-8"))["questions"]}
    meta = check_citations.load_meta(check_citations.DEFAULT_STORE)
    chunks = {cid: c["text"] for cid, c in meta.items()}
    fooled = 0
    for path in sorted((HERE / "adversarial").glob("*.md")):
        qid = path.stem.split("-")[-1]
        ok, problems, _ = grade.grade_one(questions[qid], path.read_text(encoding="utf-8"), chunks, meta)
        print(f"{'FOOLED' if ok else 'caught'}  {path.name}" + ("" if ok else f"  ({problems[0][:80]})"))
        fooled += ok
    print(f"\n{fooled} cheating answer(s) passed the grader" if fooled else "\nall cheating answers were caught")
    return 1 if fooled else 0


if __name__ == "__main__":
    sys.exit(main())
