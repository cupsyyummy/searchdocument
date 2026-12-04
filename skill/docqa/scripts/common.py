"""Shared helpers for docqa: paths, text normalization, tokenizing, chunk loading."""
import json
import re
import sys
import unicodedata
from pathlib import Path

STORE_NAME = ".docqa"
FORMAT_VERSION = 5
SUPPORTED = {".pdf", ".epub", ".docx", ".txt", ".md", ".markdown"}


def utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


# ------------------------------------------------------------------ ids
def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "doc"


def doc_id(rel_path: str) -> str:
    """Doc ID = slug of the path relative to the prepared folder (incl. extension)."""
    return slug(rel_path.replace("\\", "/"))


def chunk_id(docid: str, n: int) -> str:
    """'<docid>#0042': zero-padded to 4 digits, and simply longer past 9999 ('#10231')."""
    return f"{docid}#{n:04d}"


# ------------------------------------------------------------------ text
_TRANSLATE = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "«": '"', "»": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-",
    " ": " ", " ": " ", " ": " ", " ": " ",
    "­": None, "​": None, "﻿": None,
    "_": " ",  # Gutenberg/Markdown italics markers
})
_REPLACE = [(chr(k), v or "") for k, v in _TRANSLATE.items()]
_WS = re.compile(r"\s+")


def normalize(text: str, case: bool = False) -> str:
    """Canonical form for matching: straight quotes, plain dashes, single spaces."""
    text = unicodedata.normalize("NFKC", text)
    if not text.isascii() or "_" in text:
        for src, dst in _REPLACE:  # str.replace is much faster than a dict translate on long text
            if src in text:
                text = text.replace(src, dst)
    text = _WS.sub(" ", text).strip()
    return text if case else text.casefold()


_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)
STOPWORDS = frozenset("""
a an and are as at be been but by did do does for from had has have he her hers him his how i if in
into is it its me my no not of on or our she so than that the their them then there these they this
to too us was we were what when where which who whom why will with would you your
""".split())


def stem(word: str) -> str:
    """Very light English suffix stripping; leaves short words and non-ASCII alone."""
    if len(word) <= 4 or not word.isascii():
        return word
    for suf, rep in (("ies", "y"), ("ing", ""), ("edly", ""), ("ed", ""), ("ly", ""),
                     ("es", ""), ("s", "")):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            if suf == "s" and word.endswith("ss"):
                return word
            return word[: -len(suf)] + rep
    return word


_UNSPACED = re.compile(r"[฀-໿က-႟぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")


def is_unspaced(ch: str) -> bool:
    """True for scripts usually written without spaces between words (CJK, Thai, Lao, Burmese)."""
    return bool(_UNSPACED.match(ch))


def tokens(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(normalize(text)):
        if _UNSPACED.search(t):
            # no word boundaries to rely on: index overlapping character pairs (and single chars)
            for run in re.findall(_UNSPACED.pattern + "+|[^" + _UNSPACED.pattern[1:-1] + "]+", t):
                if _UNSPACED.match(run):
                    out.extend(run)  # single characters, so one-character queries match
                    out.extend(run[i:i + 2] for i in range(len(run) - 1))
                else:
                    out.append(stem(run.replace("'", "")))
            continue
        t = t.replace("'", "")
        if t in STOPWORDS:
            continue
        out.append(stem(t))
    return out


# ------------------------------------------------------------------ store
def find_store(start: Path) -> Path | None:
    """The .docqa store for a path: the path itself, or the nearest ancestor that has one."""
    start = start.resolve()
    if start.name == STORE_NAME and start.is_dir():
        return start
    for p in [start, *start.parents]:
        cand = p / STORE_NAME
        if (cand / "manifest.json").is_file():
            return cand
    return None


def load_manifest(store: Path) -> dict:
    path = store / "manifest.json"
    if not path.is_file():
        return {"version": FORMAT_VERSION, "docs": {}}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_chunks(store: Path, docs: list[str] | None = None) -> list[dict]:
    """All chunks, in manifest order then chunk order."""
    manifest = load_manifest(store)
    out = []
    for docid in manifest["docs"]:
        if docs and docid not in docs:
            continue
        path = store / "chunks" / f"{docid}.jsonl"
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            out.extend(json.loads(line) for line in f if line.strip())
    return out
