"""Independent ground truth for find-mode questions.

Deliberately shares NO code with skill/docqa: it reads the original files in testdata/docs itself,
with its own text extraction and its own normalization, so search.py is never checked against itself.

  python tests/ground_truth.py count "phrase" FILE            -> whole-word, case-insensitive count
  python tests/ground_truth.py chapters "phrase" FILE.txt     -> chapters (roman numerals) containing it
"""
import html
import re
import sys
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "testdata" / "docs"

QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"', "—": "-", "–": "-",
          " ": " ", "_": " "}


def norm(text: str) -> str:
    for a, b in QUOTES.items():
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).lower()


def gutenberg_body(text: str) -> str:
    s = re.search(r"\*\*\* ?START OF TH(E|IS) PROJECT GUTENBERG[^\n]*\n", text)
    e = re.search(r"\*\*\* ?END OF TH(E|IS) PROJECT GUTENBERG", text)
    return text[s.end() if s else 0: e.start() if e else len(text)]


def raw_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".txt", ".md"):
        return gutenberg_body(path.read_text(encoding="utf-8-sig"))
    if ext == ".docx":
        xml = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
        paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
        return "\n".join(html.unescape("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S))) for p in paras)
    if ext == ".epub":
        z = zipfile.ZipFile(path)
        names = sorted((n for n in z.namelist() if re.search(r"-h-(\d+)\.htm\.html$", n)),
                       key=lambda n: int(re.search(r"-h-(\d+)\.htm", n).group(1)))
        parts = []
        for n in names:
            h = z.read(n).decode("utf-8")
            h = re.sub(r"<(script|style)\b.*?</\1>", " ", h, flags=re.S)
            h = re.sub(r"<head\b.*?</head>", " ", h, flags=re.S)
            # inline tags (drop caps, page anchors) sit inside words: remove them without a space;
            # every other tag separates text
            h = re.sub(r"</?(?:span|a|i|em|b|strong|small|sup|sub|u)\b[^>]*>", "", h)
            parts.append(html.unescape(re.sub(r"<[^>]+>", " ", h)))
        return gutenberg_body("\n".join(parts))
    if ext == ".pdf":
        import fitz
        return "\n".join(p.get_text() for p in fitz.open(str(path)))
    raise SystemExit(f"unsupported: {path}")


def pattern(phrase: str) -> re.Pattern:
    words = [re.escape(w) for w in norm(phrase).split()]
    return re.compile(r"(?<![a-z0-9])" + r"\s+".join(words) + r"(?![a-z0-9])")


def count(phrase: str, path: Path) -> int:
    return len(pattern(phrase).findall(norm(raw_text(path))))


def chapters(phrase: str, path: Path) -> list[str]:
    text = gutenberg_body(path.read_text(encoding="utf-8-sig"))
    # split on chapter headings: "CHAPTER II." on its own line, or "Chapter I.]" (illustration caption)
    pieces = re.split(r"(?im)^\s*chapter\s+([ivxlc]+)\b[^\n]*$", text)
    rx = pattern(phrase)
    out = []
    for i in range(1, len(pieces), 2):
        if rx.search(norm(pieces[i + 1])):
            out.append(pieces[i].upper())
    return out


if __name__ == "__main__":
    cmd, phrase, file = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    if not file.is_absolute():
        file = DOCS / file if (DOCS / file).exists() else file
    print(count(phrase, file) if cmd == "count" else " ".join(chapters(phrase, file)))
