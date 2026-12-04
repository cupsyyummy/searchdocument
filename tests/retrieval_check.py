"""Retrieval-only check for the paraphrase set: does `search.py ask "<question as written>"` rank
the answering chunk near the top? This measures word search alone, with no rewording by Claude.

  python tests/retrieval_check.py            # testdata/paradocs, tests/paraphrase.json

The answering chunk is found independently of search.py: the chunk files are scanned for the
question's 'needle' text. A needle cut by a chunk boundary counts in either chunk.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DOCS = ROOT / "testdata" / "paradocs"
SEARCH = ROOT / "skill" / "docqa" / "scripts" / "search.py"
K = 20


def needle_chunks(needle: str) -> set[str]:
    want = re.sub(r"\s+", " ", needle).lower()
    hits = set()
    for f in (DOCS / ".docqa" / "chunks").glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                if want in re.sub(r"\s+", " ", c["text"]).lower():
                    hits.add(c["id"])
    return hits


def ranked(question: str) -> list[str]:
    out = subprocess.run([sys.executable, "-W", "ignore", str(SEARCH), "ask", question, "-k", str(K),
                          "--in", str(DOCS)], capture_output=True, text=True, encoding="utf-8").stdout
    return re.findall(r"^\[([a-z0-9-]+#\d{4,})\]", out, re.M)


def main() -> int:
    qs = [q for q in json.loads((HERE / "paraphrase.json").read_text(encoding="utf-8"))["questions"]
          if q.get("needle")]
    top1 = top8 = 0
    for q in qs:
        want = needle_chunks(q["needle"])
        if not want:
            print(f"{q['id']}: needle not found in any chunk - rebuild with tests/make_paradocs.py")
            return 2
        order = ranked(q["question"])
        rank = next((i + 1 for i, c in enumerate(order) if c in want), None)
        top1 += rank == 1
        top8 += rank is not None and rank <= 8
        print(f"{q['id']}  rank {rank if rank else f'>{K}':>4}   {q['question'][:80]}")
    n = len(qs)
    print(f"\nanswering chunk ranked 1st: {top1}/{n}; in the default top 8: {top8}/{n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
