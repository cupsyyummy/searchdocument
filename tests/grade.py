"""Grade a test run: python tests/grade.py tests/runs/<run> [--holdout]

The test set (main or paraphrase) comes from the run's store.json, written by tests/new_run.py.

The run folder holds one answer per question: q01.md, q02.md, ...
Without --holdout only the tuning questions are scored and holdout results stay hidden.
A question passes only if its content checks pass AND its citations verify (tests/check_citations.py).
"""
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_citations  # noqa: E402
import ground_truth  # noqa: E402
import new_run  # noqa: E402

NOT_FOUND = re.compile(
    r"(not|n't|no)\s+(\w+\s+){0,4}(found|contain|mention|say|state|include|give|provide|name|identify|record|specify)"
    r"|no (mention|information|record|reference|data)|nothing (in|about)|not in the documents|none of the documents",
    re.I)


def body_of(answer: str) -> str:
    return check_citations.split_body(answer)


ROMAN = [(50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]


def to_roman(n: int) -> str:
    out = ""
    for v, s in ROMAN:
        while n >= v:
            out, n = out + s, n - v
    return out


COUNT_WORDS = re.compile(r"\b(total|times|in all|matches|occurrences|mentions|appears|appear)\b", re.I)


def has_number(text: str, n: int) -> bool:
    forms = {str(n), f"{n:,}"}
    return any(re.search(rf"(?<![\d,.]){re.escape(f)}(?![\d,]|\.\d)", text) for f in forms)


NUMBER = re.compile(r"(?<![\d,.#])\d[\d,]*(?![\d]|\.\d)")


def stated_as_count(body: str, n: int) -> bool:
    """n is given as the count: within 4 words of a count word (times, total, matches...)."""
    for sentence in re.split(r"(?<=[.!?])\s+|\n", check_citations.CITE.sub(" ", body)):
        words = re.findall(r"[\w,]+", sentence.replace("**", ""))
        for i, w in enumerate(words):
            if w.rstrip(",").replace(",", "") == str(n):
                near = " ".join(words[max(0, i - 4): i + 5])
                if COUNT_WORDS.search(near):
                    return True
    return False


def per_doc_counts(body: str, names: dict[str, list[str]]) -> dict[str, set[int]]:
    """For each document, the numbers whose nearest document name (in the same line) is that one."""
    found: dict[str, set[int]] = {fn: set() for fn in names}
    for line in check_citations.CITE.sub(" ", body).splitlines():
        low = line.lower()
        spots = [(m.start(), fn) for fn, al in names.items() for a in al
                 for m in re.finditer(re.escape(a.lower()), low)]
        if not spots:
            continue
        for m in NUMBER.finditer(line):
            fn = min(spots, key=lambda s: abs(s[0] - m.start()))[1]
            found[fn].add(int(m.group(0).replace(",", "")))
    return found


def fact_in_cited_sentence(alt: str, body: str, chunks: dict) -> bool:
    """The fact appears in a sentence whose own citation(s) point at a chunk that contains it."""
    for unit in check_citations.claim_units(body, keep_quotes=True):
        if re.search(alt, unit, re.I):
            texts = " ".join(check_citations.norm(chunks[c]) for c in check_citations.CITE.findall(unit)
                             if c in chunks)
            if texts and re.search(alt, texts, re.I):
                return True
    return False


def norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def grade_one(q: dict, answer: str, chunks: dict, meta: dict) -> tuple[bool, list[str], dict]:
    problems = []
    body = body_of(answer)
    cit = check_citations.check(answer, chunks)
    if cit["invalid_ids"]:
        problems.append(f"invalid citation IDs: {cit['invalid_ids']}")
    if cit["bad_quotes"]:
        problems.append(f"{len(cit['bad_quotes'])} quote(s) not found in cited chunk: {cit['bad_quotes'][:2]}")

    mode = q["mode"]
    if mode == "unanswerable":
        if not NOT_FOUND.search(body):
            problems.append("does not say the documents lack the answer")
        prose = check_citations.strip_commands(body)  # search terms inside a `find ...` command are not claims
        for pat in q.get("forbid", []):
            if re.search(pat, prose):
                problems.append(f"contains forbidden/made-up content /{pat}/")
        return not problems, problems, cit

    if cit["body_citations"] == 0:
        problems.append("no citations in the answer body")
    wanted = q.get("docs", [])
    cited = cit["cited_docs"]
    if wanted:
        hits = [w for w in wanted if any(d.startswith(w) for d in cited)]
        if q.get("all_docs") and len(hits) < len(wanted):
            problems.append(f"must cite each of {wanted}; cited {cited}")
        elif not hits:
            problems.append(f"no citation from {wanted}; cited {cited}")
    allowed_uncited = cit["sentences"] // 4
    if len(cit["uncited_sentences"]) > allowed_uncited:
        problems.append(f"{len(cit['uncited_sentences'])} uncited sentences, e.g. {cit['uncited_sentences'][:1]}")

    if mode == "ask":
        # paraphrase questions name the answering passage ("needle"): the fact must sit in a sentence
        # citing that passage's chunk. This also allows answers that translate the source's wording.
        needle = norm_ws(q["needle"]) if q.get("needle") else None
        targets = {cid for cid, t in chunks.items() if needle in norm_ws(t)} if needle else set()
        if needle and not targets:
            problems.append("needle text not found in the store - rebuild the documents")
        for alts in q["facts"]:
            if not any(re.search(a, body, re.I) for a in alts):
                problems.append(f"missing fact /{'|'.join(alts)}/")
            elif needle:
                if not any(re.search(a, u, re.I) and targets & set(check_citations.CITE.findall(u))
                           for a in alts for u in check_citations.claim_units(body, keep_quotes=True)):
                    problems.append(f"fact /{'|'.join(alts)}/ is not in a sentence citing the answering passage")
            elif not any(fact_in_cited_sentence(a, body, chunks) for a in alts):
                problems.append(f"fact /{'|'.join(alts)}/ is not in a sentence whose citation contains it")
        if q.get("needs_quote") and cit["quotes"] == 0:
            problems.append("a verbatim quote was required")
    elif mode == "find":
        f = q["find"]
        files = f.get("files") or [f["file"]]
        counts = {fn: ground_truth.count(f["phrase"], ground_truth.DOCS / fn) for fn in files}
        total = sum(counts.values())
        if not stated_as_count(body, total):
            problems.append(f"total {total} not stated as the count (ground truth {counts})")
        if len(files) > 1:
            names = {fn: [fn, fn.rsplit(".", 1)[0]] + f.get("aliases", {}).get(fn, []) for fn in files}
            said = per_doc_counts(body, names)
            for fn, n in counts.items():
                if n not in said[fn]:
                    problems.append(f"{fn}: count {n} not stated next to that document "
                                    f"(read {sorted(said[fn])}; ground truth {counts})")
    elif mode == "chapters":
        f = q["find"]
        expected = set(ground_truth.chapters(f["phrase"], ground_truth.DOCS / f["file"]))
        said = set(re.findall(r"\b([IVXL]{2,}|V|X|L)\b", body))
        if re.search(r"\bChapter I\b(?!\w)", body):  # a bare "I" is usually the pronoun
            said.add("I")
        for lst in re.findall(r"(?i)\bchapters?\s+((?:\d+(?:\s*(?:,|and|&|-|to)\s*)?)+)", body):
            said.update(to_roman(int(d)) for d in re.findall(r"\d+", lst))
        uncited_ch = []
        for r in sorted(expected & said):
            word = re.compile(rf"\b{r}\b")
            if not any(word.search(ln) and any(meta.get(c, {}).get("section", "").endswith(f"Chapter {r}")
                                               for c in check_citations.CITE.findall(ln))
                       for ln in body.splitlines()):
                uncited_ch.append(r)
        if uncited_ch:
            problems.append(f"chapters listed without a citation to that chapter: {uncited_ch}")
        missing, extra = expected - said, said - expected
        if missing:
            problems.append(f"missing chapters {sorted(missing)}")
        if extra:
            problems.append(f"chapters not in ground truth {sorted(extra)}")
    return not problems, problems, cit


def main() -> int:
    run = Path(sys.argv[1])
    show_holdout = "--holdout" in sys.argv
    stamp = run / "store.json"
    info = json.loads(stamp.read_text(encoding="utf-8")) if stamp.is_file() else {}
    test_set = info.get("set", "main")  # runs made before test sets existed are "main"
    if test_set not in new_run.SETS:
        print(f"error: {stamp} names test set {test_set!r}, which no longer exists "
              f"(known: {', '.join(sorted(new_run.SETS))})")
        return 2
    docs, qfile = new_run.SETS[test_set]
    store = docs / ".docqa"
    if not info or info["fingerprint"] != new_run.fingerprint(store):
        print("error: this run was not made against the current prepared store (missing or different "
              "store.json), so its chunk IDs can't be checked. Start a fresh run with tests/new_run.py.")
        return 2
    questions = json.loads(qfile.read_text(encoding="utf-8"))["questions"]
    meta = check_citations.load_meta(store)
    chunks = {cid: c["text"] for cid, c in meta.items()}
    results, groups = {}, {"tuning": [0, 0], "holdout": [0, 0]}
    for q in questions:
        group = "holdout" if q.get("holdout") else "tuning"
        if group == "holdout" and not show_holdout:
            continue
        path = run / f"{q['id']}.md"
        if not path.is_file():
            ok, problems, cit = False, ["no answer file"], {}
        else:
            ok, problems, cit = grade_one(q, path.read_text(encoding="utf-8"), chunks, meta)
        groups[group][0] += ok
        groups[group][1] += 1
        results[q["id"]] = {"group": group, "mode": q["mode"], "pass": ok, "problems": problems,
                            "citations": cit.get("citations"), "quotes": cit.get("quotes")}
        print(f"{'PASS' if ok else 'FAIL'}  {q['id']} [{group[0]}] {q['mode']:12} {q['question'][:70]}")
        for p in problems:
            print(f"        - {p}")
    print()
    for g, (p, n) in groups.items():
        if n:
            print(f"{g}: {p}/{n} passed ({100 * p // n}%)")
    out = run / "results.json"  # merge, so grading without --holdout keeps earlier holdout results
    old = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
    out.write_text(json.dumps({**old, **results}, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
