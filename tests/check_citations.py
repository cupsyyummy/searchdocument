"""Verify the citations and quotes in a docqa answer.

  python tests/check_citations.py ANSWER.md [--store testdata/docs/.docqa]

Checks, per the citation contract in CLAUDE.md:
  - every [docid#nnnn] refers to a chunk that exists in the store
  - every quotation (3+ words in "...") is followed, in the same sentence or line, by a citation, and
    appears in that cited chunk (or starts in it and runs across its end into the next chunk)
    after normalizing (NFKC, whitespace, curly quotes/dashes, _italics_, case)
  - every claim (sentence, list item, table row) in the body carries a citation; lines that
    describe the searches run ("Searches: ...", or a bullet starting with a command) are exempt
The Sources section is only recognized as the last heading, followed by nothing but source lines.
Reads the store's chunk files directly; shares no code with skill/docqa.
"""
import json
import re
import sys
import unicodedata
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ROOT / "testdata" / "docs" / ".docqa"

CITE = re.compile(r"\[([a-z0-9-]+#\d{4,})\]")
QUOTE = re.compile(r"[\"“]([^\"“”\n]+?)[\"”]")
REPL = {"‘": "'", "’": "'", "“": '"', "”": '"', "—": "-", "–": "-",
        " ": " ", "_": " ", "…": "..."}


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t)
    for a, b in REPL.items():
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip().lower()


def load_store(store: Path) -> dict[str, str]:
    return {cid: c["text"] for cid, c in load_meta(store).items()}


def load_meta(store: Path) -> dict[str, dict]:
    chunks = {}
    for f in sorted((store / "chunks").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                chunks[c["id"]] = c
    return chunks


def next_id(cid: str) -> str:
    doc, n = cid.split("#")
    return f"{doc}#{int(n) + 1:04d}"


# ------------------------------------------------------------------ body / sources
SOURCES_HEAD = re.compile(r"(?im)^[\W_]*sources[\W_]*$")
SOURCE_LINE = re.compile(r"^\s*(?:[-*]\s*)?(?:\[[a-z0-9-]+#\d{4,}\])+")


def split_body(answer: str) -> str:
    """The answer minus a trailing Sources list. Text after a 'Sources' heading only counts as the
    list if every non-empty line there is a source line; otherwise everything is body."""
    heads = list(SOURCES_HEAD.finditer(answer))
    if not heads:
        return answer
    tail = answer[heads[-1].end():]
    lines = [ln for ln in tail.splitlines() if ln.strip()]
    if all(SOURCE_LINE.match(ln) for ln in lines):
        return answer[:heads[-1].start()]
    return SOURCES_HEAD.sub("", answer)


# ------------------------------------------------------------------ method lines
# A line describing how the answer was searched: it starts with "Searches"/"Searched"/"How it was counted"
# (optionally bold/italic or a bullet) and shows a `command`, or is a bullet that starts with a `command`.
METHOD_LINE = re.compile(
    r"^\s*(?:[-*]\s*|\d+\.\s*)?(?:`\s*(?:python\b|find\b|ask\b|show\b|search\.py\b|prepare\.py\b)"
    r"|[*_]*(?:searches|searched|search terms|how (?:it was|this was|i) (?:counted|searched|found))\b(?=.*`))",
    re.I)
COMMAND_SPAN = re.compile(r"`\s*(?:python|find|ask|show|search\.py|prepare\.py|--)[^`]*`", re.I)


def strip_method_lines(body: str) -> str:
    return "\n".join(line for line in body.splitlines() if not METHOD_LINE.match(line))


def strip_code(text: str) -> str:
    return re.sub(r"`[^`]*`", " ", text)


def strip_commands(text: str) -> str:
    """Remove only `command` spans (search terms shown inside a command), keep other code spans."""
    return COMMAND_SPAN.sub(" ", text)


# ------------------------------------------------------------------ claim units
ABBREV = re.compile(r"\b(Mr|Mrs|Ms|Dr|St|No|Nos|pp|p|vs|etc|e\.g|i\.e)\.", re.I)
TABLE_SEP = re.compile(r"^\s*\|[\s|:-]*\|?\s*$")


def _blocks(text: str) -> list[str]:
    lines = text.splitlines()
    kept = []
    for i, ln in enumerate(lines):
        if TABLE_SEP.match(ln):
            continue
        if ln.lstrip().startswith("|") and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1]):
            continue  # table header row
        kept.append(ln)
    text = "\n".join(kept)
    return [b for b in re.split(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+\.|\||>)\s?)", text) if b.strip()]


def is_label(unit: str) -> bool:
    """A heading-like label ("council-minutes.docx", "Chapter XII"): few words, no digits other than
    in a file name, no sentence punctuation. Labels state nothing, so they need no citation."""
    u = unit.strip(" -*_|")
    return (len(u.split()) <= 4 and not re.search(r"[.!?:;]$", u)
            and not re.search(r"\d", re.sub(r"[\w-]+\.(pdf|epub|docx|txt|md)\b", "", u)))


def claim_units(text: str, keep_quotes: bool = False) -> list[str]:
    """Sentences, list items and table rows that state something.

    Quoted text is collapsed (a quote is never split into sentences), abbreviations don't end
    sentences, ** markers are removed, and a fragment made only of citations is joined to the
    sentence before it. A short lead-in sentence ending in ':' is excused when one of the next
    three blocks carries a citation."""
    blocks = []
    for block in _blocks(text):
        block = block.strip().lstrip(">").replace("**", "")
        saved = QUOTE.findall(block)
        block = QUOTE.sub('"Q"', block)
        block = ABBREV.sub(lambda m: m.group(1), block)
        block = re.sub(r"\s+", " ", block).strip()
        units = []
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\[(])", block):
            s = s.strip()
            if not s:
                continue
            if units and re.fullmatch(r"(?:\[[a-z0-9-]+#\d{4,}\]\s*)+[.,;]?", s):
                units[-1] += " " + s  # "...claim. [id]" belongs to the claim
                continue
            units.append(s)
        units = [u for u in units if not u.startswith(("#", "Q:")) and not is_label(u) and
                 (len(re.findall(r"\w+", u)) >= 3 or CITE.search(u))]
        if keep_quotes:  # put the quoted text back, in order
            it = iter(saved)
            units = [re.sub('"Q"', lambda _m: '"' + next(it, "Q") + '"', u) for u in units]
        blocks.append((block, units))
    out = []
    for i, (block, units) in enumerate(blocks):
        if units and units[-1].endswith(":") and any(CITE.search(b) for b, _ in blocks[i + 1:i + 4]):
            if len(block.split()) <= 25:
                units = []  # a short heading + lead-in ("1. His pride. She says:") introducing cited text
            elif len(units[-1].split()) <= 15:
                units = units[:-1]  # only the lead-in sentence itself
        out.extend(units)
    return out


# ------------------------------------------------------------------ main check
def check(answer: str, chunks: dict[str, str]) -> dict:
    body = split_body(answer)
    cites = CITE.findall(answer)
    body_cites = CITE.findall(body)
    invalid = sorted({c for c in cites if c not in chunks})

    quotes, bad_quotes = 0, []
    prose = strip_code(strip_method_lines(body))  # search terms are often quoted; they are not quotations
    for m in QUOTE.finditer(prose):
        q = norm(m.group(1)).strip(" .,;:!?")
        words = len(q.split())
        if words < 3:  # titles and single words in quotes are not quotations
            continue
        # the citation that belongs to this quote: the next one in the same line and sentence
        rest = prose[m.end():].split("\n", 1)[0]
        cm = re.match(r"[^\[]*?((?:\[[a-z0-9-]+#\d{4,}\]\s*)+)", rest)
        if not cm or re.search(r"[.!?]\s+[A-Z]", ABBREV.sub("", QUOTE.sub("Q", rest[: cm.start(1)]))):
            if words >= 4:  # short uncited phrases in quotes are usually search terms or names
                quotes += 1
                bad_quotes.append({"quote": m.group(1)[:120], "cited": [], "why": "no citation for this quote"})
            continue
        quotes += 1
        ids = CITE.findall(cm.group(1))
        ok = False
        for cid in ids:
            own, nxt = norm(chunks.get(cid, "")), norm(chunks.get(next_id(cid), ""))
            if q in own or (q in own + " " + nxt and q not in nxt):
                ok = True
                break
        if not ok:
            bad_quotes.append({"quote": m.group(1)[:120], "cited": ids, "why": "not in the cited chunk"})

    sentences = claim_units(strip_method_lines(body))
    uncited = [s[:100] for s in sentences if not CITE.search(s)]
    return {"citations": len(cites), "body_citations": len(body_cites),
            "cited_docs": sorted({c.split("#")[0] for c in body_cites if c in chunks}),
            "invalid_ids": invalid, "quotes": quotes, "bad_quotes": bad_quotes,
            "sentences": len(sentences), "uncited_sentences": uncited}


if __name__ == "__main__":
    args = sys.argv[1:]
    store = DEFAULT_STORE
    if "--store" in args:
        i = args.index("--store")
        store = Path(args[i + 1])
        del args[i:i + 2]
    report = check(Path(args[0]).read_text(encoding="utf-8"), load_store(store))
    print(json.dumps(report, indent=1, ensure_ascii=False))
    sys.exit(0 if not report["invalid_ids"] and not report["bad_quotes"] else 1)
