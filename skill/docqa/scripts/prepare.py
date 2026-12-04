"""Prepare documents for docqa: extract text with locations, split into chunks, write an index.

Usage:
  python prepare.py PATH [--store DIR] [--force] [--chunk-words N] [--exclude PATTERN ...] [--no-gitignore]

PATH is a folder (all supported files inside it, recursively) or a single file. In a folder,
hidden folders, installed-package folders (node_modules, site-packages, virtualenvs, ...) and
--exclude matches are skipped; inside a git repository, so are files .gitignore ignores.
Output goes to PATH/.docqa/ (or the file's folder) unless --store is given:
  manifest.json        what was prepared, with sizes/hashes so unchanged files are skipped
  chunks/<docid>.jsonl one JSON object per chunk: id, doc, file, format, section, loc, text, ...
  terms/<docid>.jsonl  per-chunk word counts, so search does not re-tokenize every query
  INDEX.md             outline of every document: sections, chunk ID ranges, opening words
Supported: .pdf (needs PyMuPDF), .epub, .docx, .txt, .md
"""
import argparse
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (FORMAT_VERSION, STORE_NAME, SUPPORTED, chunk_id, doc_id,  # noqa: E402
                    load_manifest, tokens, utf8_stdout)
from collections import Counter  # noqa: E402

TARGET_WORDS = 450
MAX_BLOCK_WORDS = 900

# ------------------------------------------------------------------ headings
_NUM_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
              "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|first|second|third|fourth|fifth|"
              "sixth|seventh|eighth|ninth|tenth|last")
_NUMBERED = re.compile(
    r"\b(chapter|part|book|section|act|scene|canto|volume|letter|stave|chapitre|capitolo|cap[ií]tulo|kapitel|libro|parte)"
    r"(?:\s*([ivxlcdm]+|\d+)|\s+((?:the\s+)?(?:" + _NUM_WORDS + r")))\b",
    re.IGNORECASE)
_UNNUMBERED = re.compile(
    r"^\W*(prologue|epilogue|preface|introduction|appendix|afterword|foreword|contents|conclusion)\W*$",
    re.IGNORECASE)
_MD_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_ROMAN = re.compile(r"[ivxlcdm]+", re.IGNORECASE)


def heading_label(text: str, standalone: bool) -> str | None:
    """A chapter-like label for a heading, or None.

    standalone=True: the text is a short paragraph of its own (plain text), so it must *start*
    with the keyword. standalone=False: the text is already known to be a heading (EPUB <h*>),
    so the keyword may appear anywhere in it (e.g. an illustration caption before 'CHAPTER VII.').
    """
    t = " ".join(text.split())
    if standalone:
        t = t.lstrip("[(*_ ")
        m = _NUMBERED.match(t)
        if m:  # "Chapter II." / "Chapter 3: The Ball" yes; "Book I had lent her." no
            rest = t[m.end():].strip()
            if rest and rest[0].isalnum() and not all(w[:1].isupper() or not w[:1].isalpha()
                                                      for w in rest.split()):
                m = None
    else:
        m = _NUMBERED.search(t)
    if m:
        num = m.group(2) or m.group(3)
        if m.group(2) and m.start(2) == m.end(1) and not (num.isdigit() or num.isupper()):
            return None  # "CHAPTERXII" yes, "Bookmill" no
        num = num.upper() if _ROMAN.fullmatch(num) else num.lower()
        return f"{m.group(1).capitalize()} {num}"
    m = _UNNUMBERED.match(t)
    if m:
        return m.group(1).capitalize()
    return None


# ------------------------------------------------------------------ Gutenberg boilerplate
_PG_START = re.compile(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG", re.IGNORECASE)
_PG_END = re.compile(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG", re.IGNORECASE)


def strip_gutenberg_blocks(blocks: list[dict]) -> list[dict]:
    start = next((i for i, b in enumerate(blocks) if _PG_START.search(b["text"])), None)
    end = next((i for i, b in enumerate(blocks) if _PG_END.search(b["text"])), None)
    if start is not None:
        blocks = blocks[start + 1:]
        if end is not None:
            end -= start + 1
    if end is not None and end >= 0:
        blocks = blocks[:end]
    return blocks


# ------------------------------------------------------------------ extractors
# Each returns a list of blocks: {"text", "section", "heading"(bool), plus location keys}
#   txt/md: line_start, line_end   pdf: page   docx: para   epub: (section only)

def _unwrap(lines: list[str]) -> str:
    return " ".join(" ".join(lines).split())


def extract_plain(path: Path, markdown: bool) -> list[dict]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    lines = text.splitlines()

    first, last = 0, len(lines)  # 0-based slice of lines to keep
    for i, line in enumerate(lines):
        if _PG_START.search(line):
            first = i + 1
            break
    for i in range(len(lines) - 1, first - 1, -1):
        if _PG_END.search(lines[i]):
            last = i
            break

    blocks, section = [], None
    para, para_start = [], None
    in_fence = False

    def flush(end_line):
        nonlocal para, para_start, section
        if not para:
            return
        body = _unwrap(para)
        label = None
        if not markdown and len(body.split()) <= 8:
            label = heading_label(body, standalone=True)
        if label:
            section = label
        _add_text_block(blocks, body, section, bool(label),
                        {"line_start": para_start, "line_end": end_line}, para, para_start)
        para, para_start = [], None

    for i in range(first, last):
        line, lineno = lines[i], i + 1
        if markdown:
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
            m = None if in_fence else _MD_HEADING.match(line)
            if m:
                flush(lineno - 1)
                section = m.group(2).strip()
                blocks.append({"text": section, "section": section, "heading": True,
                               "line_start": lineno, "line_end": lineno})
                continue
        if line.strip():
            if para_start is None:
                para_start = lineno
            para.append(line)
        else:
            flush(lineno - 1)
    flush(last)
    return blocks


def _add_text_block(blocks, body, section, heading, loc, src_lines, src_start):
    """Append a paragraph; split very long ones on line boundaries so line ranges stay exact."""
    if len(body.split()) <= MAX_BLOCK_WORDS or len(src_lines) <= 1:
        blocks.append({"text": body, "section": section, "heading": heading, **loc})
        return
    piece, piece_start, words = [], src_start, 0
    for j, line in enumerate(src_lines):
        piece.append(line)
        words += len(line.split())
        if words >= TARGET_WORDS or j == len(src_lines) - 1:
            blocks.append({"text": _unwrap(piece), "section": section, "heading": False,
                           "line_start": piece_start, "line_end": src_start + j})
            piece, piece_start, words = [], src_start + j + 1, 0


def extract_pdf(path: Path) -> list[dict]:
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            raise RuntimeError("PDF support needs PyMuPDF: pip install pymupdf")
    doc = fitz.open(str(path))
    # stable sort on the page only: headings that start on the same page keep their document order,
    # so the last one before the page's text wins
    toc = sorted(((p, t) for _lvl, t, p in doc.get_toc() if p >= 1), key=lambda pt: pt[0])
    flags = getattr(fitz, "TEXTFLAGS_TEXT", 0) | getattr(fitz, "TEXT_DEHYPHENATE", 0)
    blocks = []
    for i, page in enumerate(doc):
        pno = i + 1
        section = None
        for p, t in toc:
            if p <= pno:
                section = " ".join(t.split())
        text = " ".join(page.get_text("text", flags=flags).split())
        if text:
            blocks.append({"text": text, "section": section, "heading": False, "page": pno})
    doc.close()
    if not blocks:
        raise RuntimeError("no extractable text (scanned PDF? OCR is not supported)")
    return blocks


class _HTMLBlocks(HTMLParser):
    BLOCK = {"p", "div", "li", "blockquote", "pre", "td", "th", "tr", "dd", "dt", "section",
             "article", "header", "footer", "table", "ul", "ol", "br", "hr", "figcaption"}
    HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.buf, self.skip, self.in_heading = [], [], 0, False

    def _flush(self):
        text = " ".join("".join(self.buf).split())
        if text:
            self.items.append((text, self.in_heading))
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.HEADINGS:
            self._flush()
            self.in_heading = True
        elif tag in self.BLOCK and not self.in_heading:
            self._flush()
        elif tag == "br" and self.in_heading:
            self.buf.append(" ")

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "hr"):
            if self.in_heading:
                self.buf.append(" ")
            else:
                self._flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.HEADINGS:
            self._flush()
            self.in_heading = False
        elif tag in self.BLOCK and not self.in_heading:
            self._flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)

    def close(self):
        super().close()
        self._flush()


def extract_epub(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        rootfile = next(el.get("full-path") for el in container.iter() if el.tag.endswith("rootfile"))
        opf = ET.fromstring(z.read(rootfile))
        base = PurePosixPath(rootfile).parent
        manifest = {el.get("id"): el.get("href") for el in opf.iter() if el.tag.endswith("}item")}
        spine = [el.get("idref") for el in opf.iter() if el.tag.endswith("}itemref")]
        names = set(z.namelist())
        blocks, section, missing = [], None, []
        for idref in spine:
            href = manifest.get(idref)
            if not href:
                continue
            # hrefs are URL-encoded and relative to the OPF file, possibly with '../'. Some books store
            # the file under its encoded name ('a%20b.xhtml') or use an absolute '/OEBPS/..' href: try those too.
            raw = href.split("#")[0]
            cands = []
            for target in (unquote(raw), raw):
                cands.append(posixpath.normpath(posixpath.join(str(base), target)))
                cands.append(posixpath.normpath(target.lstrip("/")))
            name = next((c for c in cands if c in names), None)
            if name is None:
                missing.append(href)
                continue
            parser = _HTMLBlocks()
            parser.feed(z.read(name).decode("utf-8", errors="replace"))
            parser.close()
            for text, is_heading in parser.items:
                if is_heading:
                    section = heading_label(text, standalone=False) or text[:80]
                blocks.append({"text": text, "section": section, "heading": is_heading})
    if missing:
        print(f"  WARNING {path.name}: {len(missing)} part(s) listed in the book are missing from the file "
              f"and were skipped, e.g. {missing[0]}")
    return strip_gutenberg_blocks(blocks)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADING_STYLE = re.compile(r"heading|title|titolo|titre|berschrift|encabezado|kop|rubrik", re.I)


_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


def _children(el):
    """el's children, with each mc:AlternateContent resolved to one version: its mc:Choice when that
    holds any text or paragraph, else its mc:Fallback (Word keeps the same text box in both)."""
    for child in el:
        if child.tag != f"{_MC}AlternateContent":
            yield child
            continue
        choices = [c for c in child if c.tag == f"{_MC}Choice"]
        has_content = any(e.tag in (f"{_W}p", f"{_W}t") and (e.tag == f"{_W}p" or e.text)
                          for c in choices for e in c.iter())
        picked = choices if has_content else [c for c in child if c.tag == f"{_MC}Fallback"]
        for version in picked:
            yield from _children(version)


def _docx_paragraphs(el):
    """Every w:p in document order, including paragraphs inside text boxes and tables, each text box once."""
    for child in _children(el):
        if child.tag == f"{_W}p":
            yield child
        yield from _docx_paragraphs(child)


def _docx_text(el, parts: list[str]) -> None:
    """Text of one paragraph, without the paragraphs nested in it (text boxes are their own paragraphs)."""
    for child in _children(el):
        if child.tag == f"{_W}p":
            continue
        if child.tag == f"{_W}t" and child.text:
            parts.append(child.text)
        elif child.tag in (f"{_W}tab", f"{_W}br", f"{_W}cr"):
            parts.append(" ")
        _docx_text(child, parts)


def extract_docx(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    blocks, section, n = [], None, 0
    for p in _docx_paragraphs(root):
        parts: list[str] = []
        _docx_text(p, parts)
        text = " ".join("".join(parts).split())
        if not text:
            continue
        n += 1
        style = p.find(f"{_W}pPr/{_W}pStyle")
        style = style.get(f"{_W}val", "") if style is not None else ""
        is_heading = bool(_HEADING_STYLE.search(style)) or p.find(f"{_W}pPr/{_W}outlineLvl") is not None
        if is_heading:
            section = text[:80]
        blocks.append({"text": text, "section": section, "heading": is_heading, "para": n})
    return blocks


def extract(path: Path) -> tuple[str, list[dict]]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "pdf", extract_pdf(path)
    if ext == ".epub":
        return "epub", extract_epub(path)
    if ext == ".docx":
        return "docx", extract_docx(path)
    if ext in (".md", ".markdown"):
        return "md", extract_plain(path, markdown=True)
    return "txt", extract_plain(path, markdown=False)


# ------------------------------------------------------------------ chunking
_SENT = re.compile(r"(?<=[.!?\"'”])\s+")


def _split_long(block: dict) -> list[dict]:
    """Split an over-long block on sentence boundaries (keeps its location keys)."""
    if len(block["text"].split()) <= MAX_BLOCK_WORDS:
        return [block]
    out, cur, words = [], [], 0
    for sent in _SENT.split(block["text"]):
        cur.append(sent)
        words += len(sent.split())
        if words >= TARGET_WORDS:
            out.append({**block, "text": " ".join(cur)})
            cur, words = [], 0
    if cur:
        out.append({**block, "text": " ".join(cur)})
    return out


def _span(values):
    values = [v for v in values if v is not None]
    return (min(values), max(values)) if values else (None, None)


def format_loc(fmt: str, section: str | None, blocks: list[dict]) -> tuple[str, dict]:
    if fmt == "pdf":
        a, b = _span(b_.get("page") for b_ in blocks)
        return (f"p. {a}" if a == b else f"pp. {a}-{b}"), {"page_start": a, "page_end": b}
    if fmt in ("txt", "md"):
        a, _ = _span(b_.get("line_start") for b_ in blocks)
        _, b = _span(b_.get("line_end") for b_ in blocks)
        where = f"lines {a}-{b}" if a != b else f"line {a}"
        return (f"{section}, {where}" if section else where), {"line_start": a, "line_end": b}
    if fmt == "docx":
        a, b = _span(b_.get("para") for b_ in blocks)
        where = f"para {a}" if a == b else f"para {a}-{b}"
        return (f"{section}, {where}" if section else where), {"para_start": a, "para_end": b}
    return (section or "Front matter"), {}


def make_chunks(docid: str, rel: str, fmt: str, blocks: list[dict], target: int) -> list[dict]:
    pieces = [p for b in blocks for p in _split_long(b)]
    groups, cur, words = [], [], 0
    for b in pieces:
        if cur and (b["section"] != cur[-1]["section"] or words >= target):
            groups.append(cur)
            cur, words = [], 0
        cur.append(b)
        words += len(b["text"].split())
    if cur:
        groups.append(cur)
    # fold a heading-only group into the next group, and a small tail (end of a section)
    # into the previous group of the same section, so no chunk is a lone fragment
    def words_of(g):
        return sum(len(b["text"].split()) for b in g)

    merged = []
    for g in groups:
        prev = merged[-1] if merged else None
        same = prev is not None and prev[-1]["section"] == g[0]["section"]
        if prev is not None and all(b["heading"] for b in prev):  # lone title/heading: join what follows
            outer, inner = prev[-1]["section"], g[0]["section"]
            if outer and inner and outer != inner:  # keep the parent heading visible: "Book one / Chapter I"
                g = [{**b, "section": f"{outer} / {inner}"} if b["section"] == inner else b for b in g]
            prev.extend(g)
        elif same and words_of(g) < target // 4:
            prev.extend(g)
        else:
            merged.append(g)

    chunks = []
    for n, g in enumerate(merged, start=1):
        section = g[-1]["section"]
        loc, extra = format_loc(fmt, section, g)
        text = "\n\n".join(b["text"] for b in g)
        chunks.append({"id": chunk_id(docid, n), "doc": docid, "file": rel, "format": fmt,
                       "section": section, "loc": loc, "words": len(text.split()), **extra,
                       "text": text})
    return chunks


# ------------------------------------------------------------------ index
def duplicate_groups(manifest: dict) -> list[list[str]]:
    """Documents with the same name but a different format (e.g. book.epub and book.txt)."""
    by_stem: dict[str, list[str]] = {}
    for docid, meta in manifest["docs"].items():
        stem = meta["file"].rsplit(".", 1)[0].lower()
        by_stem.setdefault(stem, []).append(docid)
    return [ids for ids in by_stem.values() if len(ids) > 1]


def write_index(store: Path, manifest: dict) -> None:
    out = ["# docqa index", "",
           "One heading per document. Lines: chunk IDs - location - opening words.",
           "Search with search.py; open chunks with `search.py show <chunk-id>`.", ""]
    for ids in duplicate_groups(manifest):
        out += [f"**Same document in several formats:** {', '.join(ids)}. Counts from `find` include every copy;",
                "report them per copy, and use `--doc` to work with one copy.", ""]
    for docid, meta in manifest["docs"].items():
        path = store / "chunks" / f"{docid}.jsonl"
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            chunks = [json.loads(line) for line in f if line.strip()]
        out.append(f"## {docid}")
        out.append(f"File: {meta['file']} ({meta['format']}, {len(chunks)} chunks, {meta['words']:,} words)")
        out.append("")
        groups = []
        for c in chunks:
            key = c["section"] or c["loc"]
            if c["section"] and groups and groups[-1][0] == key:
                groups[-1][1].append(c)
            else:
                groups.append((key, [c]))
        step = max(1, -(-len(groups) // 300))  # keep each outline to ~300 lines
        for i in range(0, len(groups), step):
            span = [c for _k, cs in groups[i:i + step] for c in cs]
            first, last = span[0], span[-1]
            ids = first["id"] if first is last else f"{first['id']}..{last['id'].split('#')[1]}"
            if first is last or first["loc"] == last["loc"]:
                locs = first["loc"]
            elif first["section"] and first["section"] == last["section"] and meta["format"] == "epub":
                locs = first["section"]
            else:
                locs = f"{first['loc']} .. {last['loc']}"
            if meta["format"] == "pdf" and first["section"]:
                locs += f" ({first['section']})"
            opening = " ".join(first["text"].split()[:14])
            out.append(f"- {ids} - {locs} - \"{opening}...\"")
        out.append("")
    (store / "INDEX.md").write_text("\n".join(out), encoding="utf-8")


# ------------------------------------------------------------------ main
def sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Folders that hold installed packages or caches, never the user's own documents. They are not
# entered at all (a virtualenv or node_modules can hold tens of thousands of README/LICENSE files).
SKIP_DIRS = {"node_modules", "bower_components", "site-packages", "dist-packages", "__pycache__"}


def _excluded(rel: str, patterns: list[str]) -> bool:
    """rel (posix, relative to the root) matches a --exclude pattern: by full path or by any one
    path component, e.g. 'build', 'docs/old/*', '*.txt'."""
    parts = rel.split("/")
    return any(fnmatch.fnmatch(rel, pat) or any(fnmatch.fnmatch(part, pat) for part in parts)
               for pat in patterns)


def _key(rel: str) -> str:
    """Path key for comparing with git's output: Windows file names are case-insensitive."""
    return rel.casefold() if os.name == "nt" else rel


def _git_ignored(root: Path) -> tuple[set[str], set[str]] | str | None:
    """What .gitignore ignores under root: (folders, files) as path keys relative to root, folders
    with a trailing '/'. Only untracked paths can be ignored, so tracked files and nested repos are
    never in it. None when root is not in a git work tree; a message string if git failed."""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-o", "-i", "--exclude-standard",
                              "--directory", "-z"], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "git took too long to list ignored files, so .gitignore was not applied"
    except OSError:
        return None  # no git installed
    if out.returncode != 0:
        return None  # not a repository
    dirs, files = set(), set()
    for raw in out.stdout.split(b"\0"):
        p = raw.decode("utf-8", "replace")
        if p:
            (dirs if p.endswith("/") else files).add(_key(p))
    return dirs, files


def store_not_ignored(store: Path) -> bool:
    """True when the store sits in a git work tree and git would not ignore it."""
    try:
        inside = subprocess.run(["git", "-C", str(store), "rev-parse", "--is-inside-work-tree"],
                                capture_output=True, text=True, timeout=30)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return False
        ignored = subprocess.run(["git", "-C", str(store.parent), "check-ignore", "-q", store.name + "/"],
                                 capture_output=True, timeout=30)
        return ignored.returncode == 1  # 0 = ignored, 1 = not ignored, 128 = error
    except (OSError, subprocess.SubprocessError):
        return False


def discover(root: Path, store: Path, exclude: list[str] = (), use_gitignore: bool = True
             ) -> tuple[list[Path], list[str], bool]:
    """Supported files under root, notes on what was left out, and whether .gitignore hid anything.

    Skipped: hidden folders (.git, .venv, ...), SKIP_DIRS, any folder holding a pyvenv.cfg
    (a virtualenv without a dot), --exclude matches, the store itself and, inside a git
    repository, paths that .gitignore ignores (unless use_gitignore is False)."""
    exclude = list(exclude)
    notes = []
    git = _git_ignored(root) if use_gitignore else None
    if isinstance(git, str):
        notes.append(git)
        git = None
    ign_dirs, ign_files = git if git else (set(), set())
    files, skipped_dirs, git_dirs, git_files = [], [], [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            sub = here / d
            rel = sub.relative_to(root).as_posix()
            if (d.startswith(".") or d in SKIP_DIRS or (sub / "pyvenv.cfg").is_file()
                    or sub == store or _excluded(rel, exclude)):
                if not d.startswith("."):
                    skipped_dirs.append(rel)
                continue
            if _key(rel + "/") in ign_dirs:
                git_dirs.append(rel)
                continue
            keep.append(d)
        dirnames[:] = keep  # os.walk does not descend into the folders removed here
        for name in sorted(filenames):
            p = here / name
            rel = p.relative_to(root).as_posix()
            if p.suffix.lower() not in SUPPORTED or _excluded(rel, exclude):
                continue
            if _key(rel) in ign_files:
                git_files += 1
                continue
            files.append(p)
    if skipped_dirs:
        notes.append("skipped folders: " + _some(skipped_dirs))
    if git_dirs or git_files:
        what = ([f"folders {_some(git_dirs)}"] if git_dirs else []) + ([f"{git_files} file(s)"] if git_files else [])
        notes.append(f"ignored by .gitignore, so not prepared: {' and '.join(what)} "
                     f"(rerun with --no-gitignore to include them)")
    return sorted(files), notes, bool(git_dirs or git_files)


def _some(items: list[str], n: int = 8) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def main() -> int:
    utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", help="folder or single file to prepare")
    ap.add_argument("--store", help=f"where to write prepared data (default: <folder>/{STORE_NAME})")
    ap.add_argument("--force", action="store_true", help="re-prepare files even if unchanged")
    ap.add_argument("--chunk-words", type=int, default=None,
                    help=f"target words per chunk (default {TARGET_WORDS}, or the size the store was built with)")
    ap.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                    help="skip files/folders matching this glob (a name like 'build' or a path like "
                         "'docs/old/*'); repeatable")
    ap.add_argument("--no-gitignore", action="store_true",
                    help="inside a git repository, also prepare files that .gitignore ignores")
    args = ap.parse_args()

    target = Path(args.path).expanduser().resolve()
    if not target.exists():
        print(f"error: {target} does not exist", file=sys.stderr)
        return 2
    single = target.is_file()
    root = target.parent if single else target
    store = Path(args.store).expanduser().resolve() if args.store else root / STORE_NAME

    if single:
        if target.suffix.lower() not in SUPPORTED:
            print(f"error: unsupported file type {target.suffix}", file=sys.stderr)
            return 2
        files, notes = [target], []
    else:
        files, notes, git_hid = discover(root, store, args.exclude, not args.no_gitignore)
        if not files and git_hid:
            # Don't guess: a home-folder repo ignoring '*' (wanted) looks like a code repo whose only
            # docs are generated ones (not wanted). Stop before touching the store and say how to proceed.
            for note in notes:
                print(f"  NOTE {note}")
            sys.stdout.flush()  # keep the NOTEs before the error when both streams go to one place
            print(f"error: no documents to prepare in {root}: the supported files found are ignored by "
                  ".gitignore (or --exclude). If they are the documents you want, rerun with --no-gitignore.",
                  file=sys.stderr)
            return 1

    # Never write into (or clean) a folder that isn't a docqa store: --store may point anywhere.
    try:
        manifest = load_manifest(store)
    except (OSError, ValueError):
        manifest = None
    if not (isinstance(manifest, dict) and isinstance(manifest.get("docs"), dict)
            and isinstance(manifest.get("version"), int)):
        print(f"error: {store} has a manifest.json that is not a docqa store's; choose another --store",
              file=sys.stderr)
        return 2
    (store / "chunks").mkdir(parents=True, exist_ok=True)
    (store / "terms").mkdir(parents=True, exist_ok=True)
    if store_not_ignored(store):
        notes.append(f"the store {store.name}/ is inside a git repository and not ignored: add "
                     f"'{STORE_NAME}/' to .gitignore, or use --store to put it elsewhere")

    if manifest.get("version") != FORMAT_VERSION:
        manifest = {"version": FORMAT_VERSION, "docs": {}}
        args.force = True
        for old_file in [*(store / "chunks").glob("*.jsonl"), *(store / "terms").glob("*.jsonl")]:
            old_file.unlink()  # old-format data: nothing in it can be trusted, and none of it is listed any more
    docs = manifest["docs"]
    if args.chunk_words is None:  # keep the size the store was built with
        sizes = {d.get("chunk_words") for d in docs.values()}
        args.chunk_words = sizes.pop() if len(sizes) == 1 and None not in sizes else TARGET_WORDS
    if args.chunk_words < 20:
        print("error: --chunk-words must be at least 20", file=sys.stderr)
        return 2
    prepared, skipped, failed = [], [], []
    seen = set()

    for path in files:
        rel = path.relative_to(root).as_posix()
        docid = doc_id(rel)
        if docid in seen:
            failed.append((rel, f"doc ID {docid} collides with another file; rename one"))
            continue
        seen.add(docid)
        st = path.stat()
        old = docs.get(docid)
        if old and not args.force and old.get("file") == rel:
            if (old["size"] == st.st_size and old["mtime_ns"] == st.st_mtime_ns
                    and old.get("chunk_words") == args.chunk_words):
                skipped.append(rel)
                continue
            digest = sha1(path)
            if old["sha1"] == digest and old.get("chunk_words") == args.chunk_words:
                old["mtime_ns"] = st.st_mtime_ns
                skipped.append(rel)
                continue
        try:
            fmt, blocks = extract(path)
            if not blocks:
                raise RuntimeError("no text found")
            chunks = make_chunks(docid, rel, fmt, blocks, args.chunk_words)
        except Exception as e:  # noqa: BLE001 - report and continue with other files
            failed.append((rel, f"{type(e).__name__}: {e}"))
            if docs.pop(docid, None):  # never keep serving chunks from an older version of the file
                (store / "chunks" / f"{docid}.jsonl").unlink(missing_ok=True)
                (store / "terms" / f"{docid}.jsonl").unlink(missing_ok=True)
            continue
        with open(store / "chunks" / f"{docid}.jsonl", "w", encoding="utf-8") as f:
            for c in chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        with open(store / "terms" / f"{docid}.jsonl", "w", encoding="utf-8") as f:
            for c in chunks:
                tf = Counter(tokens(c["text"]))
                f.write(json.dumps({"id": c["id"], "tf": tf}, ensure_ascii=False) + "\n")
        docs[docid] = {"file": rel, "format": fmt, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                       "sha1": sha1(path), "chunks": len(chunks), "chunk_words": args.chunk_words,
                       "words": sum(c["words"] for c in chunks),
                       "sections": len({c["section"] for c in chunks if c["section"]})}
        prepared.append(rel)

    if not single:  # forget documents that are no longer in the folder
        for docid in [d for d in docs if d not in seen]:
            docs.pop(docid)
            (store / "chunks" / f"{docid}.jsonl").unlink(missing_ok=True)
            (store / "terms" / f"{docid}.jsonl").unlink(missing_ok=True)

    with open(store / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    write_index(store, manifest)

    print(f"store: {store}")
    for docid, meta in docs.items():
        mark = "prepared" if meta["file"] in prepared else "unchanged"
        print(f"  {docid:40} {meta['format']:5} {meta['chunks']:5} chunks {meta['words']:>9,} words  "
              f"{meta['sections']:4} sections  [{mark}]")
    for rel, err in failed:
        print(f"  FAILED {rel}: {err}")
    for ids in duplicate_groups(manifest):
        print(f"  NOTE same document in several formats: {', '.join(ids)} (find totals include every copy)")
    for note in notes:
        print(f"  NOTE {note}")
    print(f"{len(prepared)} prepared, {len(skipped)} unchanged, {len(failed)} failed. "
          f"Outline: {store / 'INDEX.md'}")
    return 1 if failed and not docs else 0


if __name__ == "__main__":
    sys.exit(main())
