---
name: docqa
description: Answer questions about a book or a set of documents (PDF, EPUB, DOCX, TXT, Markdown) with a cited location for every claim, or find every occurrence of a name, phrase or topic. Use when the user points at a book, a document or a folder of documents and asks what it says, where something is, how often something appears, for quotes or passages, or for a summary of part or all of it, including the documentation of a code repository. Not for code files or spreadsheets.
---

# docqa: questions and searches over books and documents

Answers come **only from the documents**, and every claim carries a citation the user can check.
Two scripts do the mechanical work; you do the reading and the answering.

Scripts live in this skill's folder (the "Base directory" shown when the skill loads), referred to below as `<skill>`.
Run them with `python`. Quote paths that contain spaces. Commands are the same in PowerShell and Bash.

## 1. Prepare (always first, it is cheap)

```
python "<skill>/scripts/prepare.py" "<folder or file>"
```

- Extracts text with locations, splits it into chunks of about 450 words, and writes `<folder>/.docqa/`.
  For a single file, the store is created in that file's folder and only that file is prepared.
- Unchanged files are skipped and nothing is rewritten, so run it every time; it also picks up new or edited files.
- Read its summary: chunk counts, and any `FAILED` lines (e.g. a scanned PDF with no text: OCR is not supported, tell the user).
- **A code repository** works too, for its documentation only (README, `docs/`, changelogs, PDFs): code files are
  never prepared. Hidden folders, `node_modules`, `site-packages`, virtualenvs and, inside a git repository,
  files `.gitignore` ignores are skipped; the `NOTE` lines say what was left out. Add `--exclude <pattern>`
  (repeatable; a folder name like `build` or a path like `docs/old/*`) for other generated or vendored folders,
  `--no-gitignore` if the user wants ignored files too. If a `NOTE` says documents the user asked about were
  ignored by `.gitignore`, or prepare stops because everything found is ignored, rerun with `--no-gitignore`
  when those are clearly the user's documents; if they look like generated output, ask the user first. If it notes the store is not ignored, tell the user
  (suggest adding `.docqa/` to `.gitignore`); don't edit their `.gitignore` yourself. For questions about the
  code itself, read the code with your normal tools instead.
- If it prints `NOTE same document in several formats`, counts from `find` include every copy: report counts per
  copy, and pass `--doc` to pick one copy for reading and citing.
- Then read `<folder>/.docqa/INDEX.md` for orientation: one line per section with chunk IDs and opening words.
  For a large collection, read just the part for the documents you need.
- **Small documents**: when the documents a question is about add up to about 20 chunks or fewer (count them in
  INDEX.md, ignoring unrelated documents in the folder), skip the searching and `show` all of those chunks; it is
  quicker and nothing is missed.
- Only the document text is prepared: Project Gutenberg's header and licence are left out, so counts and answers
  cover the work itself.

## 2. Pick the mode

**Find mode**: "where", "every mention", "how many times", "list all", "which chapters mention".

```
python "<skill>/scripts/search.py" find "phrase" --in "<folder>" [--doc DOCID ...] [--count | --by-section | --limit all]
```

- `--count`: totals only. `--by-section`: count per chapter/section with the chunk IDs that contain matches
  (use it for "which chapters mention X"). `--limit all`: list every match. `--doc` can be given several times.

- Matching ignores case, line wraps, curly vs straight quotes, dash styles and `_italic_` markers; it is
  whole-word unless `--partial` (Chinese/Japanese/Korean text is matched without word boundaries automatically).
  Accents are not folded: `naive` does not find `naïve`, so search accented spellings too.
- The totals printed first are always complete. The listing stops at `--limit` (default 50); use `--limit all`
  when the user wants every occurrence.
- Count exactly what the user asked for. Then check variants (plural/singular, titles such as "Dr. Varga" vs
  "Varga", spellings, abbreviations), e.g. `--regex "(Dr\.? )?Varga'?s?"` or `--partial`. If a variant adds matches,
  report it as a separate number; don't silently fold it into the main count. Say which forms you searched.
- Counts must come from the script output, never estimated.
- **Find answers need citations too**: cite where the matches are. Up to about 20 matches, cite each one; beyond
  that, give the per-section breakdown from `--by-section` (it prints each chunk's location for the Sources list)
  with the chunk IDs on each section line.
- To catch plurals of a phrase quickly, run `--partial` on the last word's stem ("water meter" -> `"water meter"
  --partial` also finds "water meters"), then subtract the exact count to report the variant separately.
- `find` labels a match with its chunk's section. Chunks never cross chapters, but a chapter's last chunk can hold
  material printed before the next heading (e.g. an illustration caption); for "which chapters" answers, read the
  snippet of any match that sits right before a heading.

**Ask mode**: any other question about content.

```
python "<skill>/scripts/search.py" ask "keywords or question" --in "<folder>" [-k 8] [--doc DOCID]
python "<skill>/scripts/search.py" show CHUNK-ID [CHUNK-ID ...] --in "<folder>" [--context 1]
```

1. Run `ask` 2-4 times with different wordings: the user's words, likely words in the text (names, synonyms,
   period vocabulary), and a narrower query once you know more. `ask` prints only the best passage of each chunk.
2. `show` the promising chunks **in full** before answering. Use `--context 1` when the answer may continue
   into the neighbouring chunk (dialogue, letters, lists).
3. If the first round finds nothing relevant, try other terms, then `find` on a distinctive word, before
   concluding the documents don't say.

**Whole-document questions** ("summarize the book", "how does X change from start to end", "compare all
the reports"): use INDEX.md to plan which chunk ranges matter. If you would need to read more than about 40 chunks,
split the ranges across subagents. Give each one the commands above, its chunk range, the question, and the
citation rules below, and ask for cited notes back. Then combine the notes, keeping their citations.

## 3. Answer rules

- **Every sentence that states something from the documents ends with its citation** in square brackets:
  `[chunk-id]`, for example `[annual-report-pdf#0042]`. Several sources: `[a#0001][b#0007]`. One citation at the
  end of a paragraph is not enough; a reader checks sentence by sentence. Your own reasoning (arithmetic,
  comparisons) is marked as such ("By my calculation, ...") and cites the chunks it is based on.
- Describing how you searched needs no citation: put it after the answer, on a line starting `Searches:` followed
  by the commands in backticks (e.g. ``Searches: `find "lease"` (0 matches), `ask "renewal notice"` ``). Only the
  search itself goes there; anything you learned from the documents is a claim and needs its citation.
- **Quotes are exact**: `"copied text" [chunk-id]`, copied from `show` output (the original text; `find` shows
  normalized text). Never quote across a `...` cut. Shorten with your own words outside the quote, not inside it.
- **Only from the documents.** Even if you know the book, don't add facts you did not read in a chunk.
  If the user asks for outside knowledge, label it clearly as such and give it no citation. If a question is
  entirely outside the documents, say so and offer outside knowledge; don't volunteer it.
- **Not found is an answer**: say the documents don't contain it, and list the searches you ran.
- If sources disagree, give both, each with its citation. If the same text exists in two formats (e.g. an EPUB
  and a PDF of the same report), use one of them consistently, preferring the one with the most precise
  locations (PDF pages or TXT line ranges over EPUB chapters) unless the user names a format; say which you used.
- Sources: one entry per cited ID. For long find answers you may group IDs that share a section on one line.
- End with a **Sources** list that turns each cited ID into something a person can open:
  `[annual-report-pdf#0042]: annual-report.pdf, pp. 31-32`.
  Locations come from the script output: PDF page numbers, EPUB chapter, TXT/MD heading + line range,
  DOCX heading + paragraph range (paragraphs counted from 1, empty ones skipped).

## Example

> **Q:** When does the lease end, and can it be renewed?
>
> The lease runs until 30 June 2031 [office-lease-pdf#0003]. It can be renewed once, for five years, if the tenant
> gives notice "no later than nine months before the expiry date" [office-lease-pdf#0011].
>
> **Sources**
> - [office-lease-pdf#0003]: office-lease.pdf, p. 2
> - [office-lease-pdf#0011]: office-lease.pdf, pp. 7-8
