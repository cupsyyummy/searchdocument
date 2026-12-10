# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A workshop for building Claude Code skills. The second one is **decision-log** (`skill/decision-log/`): Claude records each decision (`D-NNN`) and each costly-to-find fact (`F-NNN`, with its source) in the project's `.claude/decisions.md`, and a `SessionStart` hook (matcher `compact`, added by `scripts/install_hook.py`) puts the active ones back into context after compaction, decisions first, within 9,000 characters. Its tests: `python tests/decision_log/test_decision_log.py` (all in temp folders). The third is **placefinder** (`skill/placefinder/`): Claude turns a request like "best barber in Monza near the park" into a params JSON, and `scripts/placefinder.py` searches the Google Places API (New), filters, scores and prints JSON; `rank` ranks places collected in a browser when there is no key. With `fuel` in the params (Italy only) it ranks petrol stations by the Ministry's daily Osservaprezzi CSVs (free, cached once a day in `~/.placefinder/fuel/`); the CSVs are unquoted and `|` can appear inside station names. Its tests are offline with a fake transport: `python tests/placefinder/test_placefinder.py`; the parsing set is `tests/placefinder/parsing.json`, graded with `python tests/placefinder/check_parsing.py tests/runs/placefinder-rN` (runners get only the request text and SKILL.md; p21-p25 and p31-p35 are held out). Never put an API key in the repo; live calls cost money, so run one only with the user's go-ahead. The rest of this file is about the first one, **docqa**: hand it a book or a folder of documents (PDF, EPUB, DOCX, TXT, MD) and it answers questions about them ("ask" mode) or lists every occurrence of something ("find" mode), citing a location for every claim. No vector database: word-level search (BM25) plus exact phrase search.

## Layout

- `skill/docqa/` — **the installable skill only**: `SKILL.md` + `scripts/`. Nothing test-related goes here; this folder is what gets copied to `~/.claude/skills/docqa/`.
- `tests/` — test questions with known answers, the citation checker, and the independent ground-truth script for find mode.
- `testdata/raw/` — downloaded Gutenberg files (untouched). `testdata/docs/` — the document set the tests run against, including synthetic documents whose facts are invented (so answers can't come from model memory).
- `.claude/agents/skill-reviewer.md` — read-only reviewer subagent.

## Citation contract (shared by prepare, search, SKILL.md and the checker — change all four together)

- Prepared data lives in `<documents folder>/.docqa/`.
- Store contents: `manifest.json` (per doc: file, format, size, mtime, sha1, counts), `chunks/<docid>.jsonl` (one chunk per line: `id, doc, file, format, section, loc, words, text` plus `line_start/line_end`, `page_start/page_end` or `para_start/para_end`), `terms/<docid>.jsonl` (cached per-chunk word counts for ranking), `INDEX.md` (outline).
- **Doc ID**: slug of the file's path relative to the prepared folder, including extension, e.g. `pride-and-prejudice.epub` → `pride-and-prejudice-epub`, `sub/notes.md` → `sub-notes-md`.
- **Chunk ID**: `<docid>#<nnnn>` (zero-padded to 4 digits, more past #9999), e.g. `pride-and-prejudice-epub#0042`, `big-pdf#10231`.
- **Location** (`loc`, human-readable, stored per chunk):
  - PDF: real page numbers — `p. 12` / `pp. 12-13`
  - EPUB: chapter/heading from the book's own structure — `Chapter 12` (never fitz's reflowed page numbers)
  - TXT / MD: detected chapter or heading plus line range — `Chapter 12, lines 340-410`
  - DOCX: nearest heading plus paragraph range — `Methods, para 4-9`
- **In answers**: every claim ends with `[chunk-id]`; a direct quote is written as `"exact text" [chunk-id]`. The checker verifies that each cited chunk exists and that each quote appears in that chunk after normalizing (NFKC, whitespace, curly quotes/dashes, `_` italic markers, case). Quotes are copied from `show` output; `find` prints normalized text. A correct answer without valid citations counts as a fail.

## Commands

```
python tests/make_testdocs.py                                   # rebuild testdata/docs (copies the book, writes synthetic PDF/DOCX/MD)
python skill/docqa/scripts/prepare.py testdata/docs [--force]   # prepare the test set into testdata/docs/.docqa
#   folders: skips hidden dirs, node_modules/site-packages/virtualenvs, --exclude PATTERN, and .gitignore'd files (--no-gitignore)
python skill/docqa/scripts/search.py ask  "query"  --in testdata/docs
python skill/docqa/scripts/search.py find "phrase" --in testdata/docs [--count]
python skill/docqa/scripts/search.py show <chunk-id> --in testdata/docs
```

Testing (the improvement loop):

```
python tests/new_run.py rN                  # prepare the store and create tests/runs/rN with its fingerprint
#   then have runner subagents answer the questions into tests/runs/rN/qNN.md (give them the question
#   text only — never tests/questions.json — and forbid reading tests/, testdata/raw and .claude)
python tests/grade.py tests/runs/rN         # tuning questions only
python tests/grade.py tests/runs/rN --holdout   # also the 5 holdout questions: only for the final run
python tests/check_adversarial.py           # every cheating answer in tests/adversarial/ must still fail
python tests/check_citations.py ANSWER.md   # citation/quote report for one answer
python tests/ground_truth.py count "phrase" pride-and-prejudice.epub   # independent find counts
```

Paraphrase set (questions worded unlike the text; measures whether word search misses things):

```
python tests/make_paradocs.py               # rebuild testdata/paradocs (long synthetic EN + IT logs)
python tests/retrieval_check.py             # rank of the answering chunk for each question as written, no rewording
python tests/new_run.py rNp --set paraphrase    # then runners answer tests/paraphrase.json's questions into pNN.md
python tests/grade.py tests/runs/rNp        # the set is read from the run's store.json
```

Runner prompts may forbid the documents and tests/, but should allow `.docqa/INDEX.md`, which SKILL.md tells them to read.

A run whose fingerprint no longer matches the store (after a chunking change) can't be graded; start a new one. When a review finds a way to fool the grader, add the answer to `tests/adversarial/<prefix>-<qid>.md`.

Chunks of different sizes: `--chunk-words N` on prepare (default 450). Bump `FORMAT_VERSION` in `common.py` when the store format changes; old stores are then rebuilt automatically.

## Working rules

- **After every big change, run the `skill-reviewer` agent** and fix what it finds before moving on. A big change is: a new or substantially rewritten script; any change to chunking, the index or the citation format; changes to SKILL.md's workflow or rules; a new dependency; changes to the test questions or scoring. Pass it the changed files and a one-line summary. Typos and one-line fixes skip review. If `skill-reviewer` isn't available as an agent type, run a general-purpose agent with that file's contents as the prompt.
- Scripts must work on Windows: `encoding="utf-8"` on every `open()`, and `sys.stdout.reconfigure(encoding="utf-8")` at the top of each script.
- Dependencies: stdlib only, except PyMuPDF (`fitz`) for PDF. Keep it that way unless there's a strong reason.
- Find-mode ground truth comes from `tests/` code that is independent of `search.py` — never validate search with itself.
- Nothing in `skill/` may special-case test questions or test documents.
