"""Search documents prepared by prepare.py.

Usage:
  python search.py ask  "question or keywords" [--in PATH] [-k 8] [--doc DOCID] [--full]
  python search.py find "exact phrase"         [--in PATH] [--doc DOCID] [--regex] [--case] [--partial] [--limit 50] [--count]
  python search.py show CHUNK-ID [CHUNK-ID ...] [--in PATH] [--context N]

--in is the prepared folder (or any folder/file inside it, or the .docqa store itself);
default is the current directory.

ask   ranks chunks by relevance (BM25 over lightly stemmed words) and prints the best passage of each.
find  lists EVERY occurrence of a phrase (whitespace, curly quotes and dashes are normalized;
      case-insensitive and whole-word unless --case / --partial). Totals are always complete,
      even when the listing is cut by --limit. Matches running across a chunk boundary are found too.
show  prints whole chunks, optionally with N neighbouring chunks on each side.
"""
import argparse
import bisect
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import find_store, is_unspaced, load_chunks, load_manifest, normalize, tokens, utf8_stdout  # noqa: E402


def resolve_docs(store: Path, wanted: list[str] | None) -> list[str] | None:
    if not wanted:
        return None
    all_docs = list(load_manifest(store)["docs"])
    out = []
    for w in wanted:
        hits = [d for d in all_docs if d == w] or [d for d in all_docs if d.startswith(w)] \
            or [d for d in all_docs if w in d]
        if not hits:
            sys.exit(f"error: no prepared document matches --doc {w!r}. Prepared: {', '.join(all_docs)}")
        out.extend(hits)
    return out


# ------------------------------------------------------------------ ask
def load_terms(store: Path, chunks: list[dict]) -> list[Counter]:
    """Per-chunk word counts: from terms/ (written by prepare.py), else computed now."""
    cache: dict[str, dict] = {}
    for docid in {c["doc"] for c in chunks}:
        path = store / "terms" / f"{docid}.jsonl"
        if path.is_file():
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        rec = json.loads(line)
                        cache[rec["id"]] = rec["tf"]
    return [Counter(cache[c["id"]]) if c["id"] in cache else Counter(tokens(c["text"])) for c in chunks]


def best_window(text: str, qterms: set[str], width: int = 60) -> str:
    words = text.split()
    if len(words) <= width:
        return " ".join(words)
    marks = [1 if any(t in qterms for t in tokens(w)) else 0 for w in words]
    best, best_i, cur = -1, 0, sum(marks[:width])
    for i in range(len(words) - width + 1):
        if i:
            cur += marks[i + width - 1] - marks[i - 1]
        if cur > best:
            best, best_i = cur, i
    pre = "... " if best_i else ""
    post = " ..." if best_i + width < len(words) else ""
    return pre + " ".join(words[best_i:best_i + width]) + post


def cmd_ask(store: Path, args) -> int:
    chunks = load_chunks(store, resolve_docs(store, args.doc))
    q = tokens(args.query)
    if not q:
        print("error: the query has no searchable words (only stopwords?). Try find for exact phrases.")
        return 2
    docs_tf = load_terms(store, chunks)
    lengths = [sum(tf.values()) for tf in docs_tf]
    n = len(chunks)
    avg = (sum(lengths) / n) if n else 1
    df = Counter(t for tf in docs_tf for t in set(tf) if t in set(q))
    k1, b = 1.5, 0.75
    qcount = Counter(q)
    phrase = normalize(args.query)
    scores = []
    for i, tf in enumerate(docs_tf):
        s = 0.0
        for t, qc in qcount.items():
            f = tf.get(t, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += qc * idf * f * (k1 + 1) / (f + k1 * (1 - b + b * lengths[i] / avg))
        if s and len(phrase) > 3 and phrase in normalize(chunks[i]["text"]):
            s *= 1.5  # the whole query appears verbatim
        if s:
            scores.append((s, i))
    scores.sort(reverse=True)
    top = scores[: args.k]
    if not top:
        print(f'No chunk contains any of: {", ".join(sorted(set(q)))}. Try other words or synonyms.')
        return 0  # nothing found is a valid answer
    print(f"{len(scores)} chunks match; top {len(top)} (search terms: {' '.join(sorted(set(q)))})\n")
    qset = set(q)
    for s, i in top:
        c = chunks[i]
        print(f"[{c['id']}] {c['loc']}  (score {s:.1f})")
        body = c["text"] if args.full else best_window(c["text"], qset)
        print("  " + body.replace("\n\n", "\n  ") + "\n")
    return 0


# ------------------------------------------------------------------ find
def _limit(v: str) -> str:
    if v == "all":
        return v
    if not v.isdigit():
        raise argparse.ArgumentTypeError("use a number >= 0 or 'all'")
    return v


def cmd_find(store: Path, args) -> int:
    chunks = load_chunks(store, resolve_docs(store, args.doc))
    if args.regex:
        pattern = args.phrase
    else:
        needle = normalize(args.phrase, case=True)
        if not needle:
            print("error: empty phrase")
            return 2
        pattern = r"\s+".join(re.escape(w) for w in needle.split())  # any whitespace between words
        if not args.partial:  # whole-word, except next to scripts written without spaces (CJK, Thai)
            if re.match(r"\w", needle) and not is_unspaced(needle[0]):
                pattern = r"(?<!\w)" + pattern
            if re.search(r"\w$", needle) and not is_unspaced(needle[-1]):
                pattern += r"(?!\w)"
    flags = 0 if args.case else re.IGNORECASE
    try:
        rx = re.compile(pattern, flags)
    except re.error as e:
        print(f"error: bad regex: {e}")
        return 2

    # one normalized string per document, with chunk start offsets, so matches can cross chunk edges
    by_doc: dict[str, list[dict]] = {}
    for c in chunks:
        by_doc.setdefault(c["doc"], []).append(c)
    results, per_doc = [], Counter()
    for docid, cs in by_doc.items():
        parts, starts, pos = [], [], 0
        for c in cs:
            t = normalize(c["text"], case=True)
            starts.append(pos)
            parts.append(t)
            pos += len(t) + 1
        full = " ".join(parts)
        for m in rx.finditer(full):
            if m.end() == m.start():
                continue
            ci = bisect.bisect_right(starts, m.start()) - 1
            cj = bisect.bisect_right(starts, m.end() - 1) - 1
            a, z = max(0, m.start() - 70), min(len(full), m.end() + 70)
            ctx = ("..." if a else "") + full[a:m.start()] + "<<" + m.group(0) + ">>" + full[m.end():z] + ("..." if z < len(full) else "")
            results.append((cs[ci], cs[cj] if cj != ci else None, ctx))
            per_doc[docid] += 1

    total = len(results)
    label = args.phrase if not args.regex else f"/{args.phrase}/"
    print(f'{total} matches for "{label}" in {len(per_doc)} document(s)'
          + (f" (of {len(by_doc)} searched)" if by_doc else ""))
    for docid, cnt in per_doc.most_common():
        print(f"  {docid}: {cnt}")
    if not total:
        return 0  # "no matches" is a valid answer, not an error
    if args.by_section:
        print("\nBy section (document order): count - section - chunk IDs with matches")
        groups: dict[tuple, list] = {}
        for c, _c2, _ctx in results:
            key = (c["doc"], c["section"] or "(no section)")
            groups.setdefault(key, []).append(c)
        for (docid, section), ids in groups.items():
            locs = {c["id"]: c["loc"] for c in ids}
            print(f"  {len(ids):4}  {docid} | {section} | " + "; ".join(f"[{i}] {locs[i]}" for i in
                                                                         dict.fromkeys(c["id"] for c in ids)))
        print(f"  {len(groups)} section(s) with matches")
    if args.count or args.by_section:
        return 0
    print()
    limit = total if args.limit == "all" else int(args.limit)
    for c, c2, ctx in results[:limit]:
        cont = f" (continues into {c2['id']})" if c2 else ""
        print(f"[{c['id']}] {c['loc']}{cont}\n  {ctx}")
    if total > limit:
        print(f"\n... {total - limit} more not shown (use --limit all, --by-section, or --doc to see them)")
    return 0


# ------------------------------------------------------------------ show
def cmd_show(store: Path, args) -> int:
    chunks = load_chunks(store)
    index = {c["id"]: i for i, c in enumerate(chunks)}
    shown, code = set(), 0
    for cid in args.ids:
        cid = cid.strip("[]")
        if cid not in index:
            print(f"error: no chunk {cid!r}")
            code = 1
            continue
        i = index[cid]
        for j in range(i - args.context, i + args.context + 1):
            if 0 <= j < len(chunks) and chunks[j]["doc"] == chunks[i]["doc"] and j not in shown:
                shown.add(j)
                c = chunks[j]
                where = c["loc"] + (f" ({c['section']})" if c["format"] == "pdf" and c.get("section") else "")
                print(f"===== [{c['id']}] {where}  ({c['file']})")
                print(c["text"] + "\n")
    return code


def main() -> int:
    utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common_args(p):
        p.add_argument("--in", dest="where", default=".", help="prepared folder (default: current dir)")

    p = sub.add_parser("ask", help="rank chunks by relevance to a question")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=8, help="how many chunks to return (default 8)")
    p.add_argument("--doc", action="append", help="limit to a document ID (prefix ok); repeatable")
    p.add_argument("--full", action="store_true", help="print whole chunks instead of the best passage")
    common_args(p)

    p = sub.add_parser("find", help="list every occurrence of a phrase")
    p.add_argument("phrase")
    p.add_argument("--doc", action="append", help="limit to a document ID (prefix ok); repeatable")
    p.add_argument("--regex", action="store_true", help="treat phrase as a regular expression (on normalized text)")
    p.add_argument("--case", action="store_true", help="case-sensitive")
    p.add_argument("--partial", action="store_true", help="also match inside longer words")
    p.add_argument("--limit", default="50", type=_limit,
                   help="max matches to list, or 'all' (totals are always complete)")
    p.add_argument("--count", action="store_true", help="only print the totals")
    p.add_argument("--by-section", action="store_true",
                   help="print match counts per chapter/section, with the chunk IDs, instead of each match")
    common_args(p)

    p = sub.add_parser("show", help="print whole chunks by ID")
    p.add_argument("ids", nargs="+")
    p.add_argument("--context", type=int, default=0, help="also show N neighbouring chunks each side")
    common_args(p)

    args = ap.parse_args()
    store = find_store(Path(args.where).expanduser())
    if store is None:
        print(f"error: no prepared documents found at or above {Path(args.where).resolve()}. "
              "Run prepare.py on the folder first.")
        return 2
    return {"ask": cmd_ask, "find": cmd_find, "show": cmd_show}[args.cmd](store, args)


if __name__ == "__main__":
    sys.exit(main())
