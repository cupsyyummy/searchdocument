# docqa: ask questions about books and documents

A [Claude Code](https://claude.com/claude-code) skill. Point it at a book or a folder of documents (PDF, EPUB, DOCX, TXT, Markdown) and:

- **ask** questions about what they say, or
- **find** every occurrence of a name, phrase or topic, with exact counts.

Every claim in an answer carries a citation such as `[annual-report-pdf#0042]`, plus a Sources list with the file and location (PDF page, EPUB chapter, TXT/MD heading and line range, DOCX heading and paragraph). Quotes are copied word for word. If the documents don't contain the answer, it says so instead of guessing.

No vector database and no API keys: text extraction, word-ranked search (BM25) and exact phrase search, all local. Python standard library only, plus [PyMuPDF](https://pymupdf.readthedocs.io/) for PDFs.

## Install

Copy `skill/docqa/` to your Claude Code skills folder:

```
# macOS / Linux
cp -r skill/docqa ~/.claude/skills/docqa
```

```powershell
# Windows (PowerShell)
Copy-Item -Recurse skill\docqa "$HOME\.claude\skills\docqa"
```

For PDF support: `pip install pymupdf`. Start a new Claude Code session; the skill is picked up when you ask about a document, e.g. *"In ~/books, which chapters mention the lighthouse?"*

## How it works

1. `scripts/prepare.py <folder>` extracts text with locations, splits it into ~450-word chunks and writes `<folder>/.docqa/` (chunks, cached word counts, and an `INDEX.md` outline). Unchanged files are skipped on later runs.
2. `scripts/search.py ask "..."` ranks chunks for a question; `find "..."` lists every match (also across line wraps and chunk edges; `--count`, `--by-section`, `--limit all`); `show <chunk-id>` prints a chunk in full.
3. `SKILL.md` tells Claude how to use them: search with several wordings, read chunks in full, cite every sentence, quote exactly, and split whole-book questions across subagents.

Pointed at a code repository, it prepares the documentation (README, `docs/`, PDFs) and never the code. It skips hidden folders, `node_modules`, `site-packages`, virtualenvs and anything `.gitignore` ignores. Use `--exclude <pattern>` for other folders and `--no-gitignore` to include ignored files.

Limits: no OCR for scanned PDFs; accents aren't folded (`naive` won't find `naïve`); EPUB locations are chapter-level only.

## Repository layout

| Path | What |
|---|---|
| `skill/docqa/` | The installable skill: `SKILL.md` and `scripts/` |
| `tests/` | Test questions, grader, citation checker, independent ground-truth counts, cheating answers the grader must reject |
| `testdata/` | *Pride and Prejudice* (Project Gutenberg, public domain) as TXT and EPUB, plus synthetic PDF/DOCX/MD documents with invented facts |
| `tests/runs/` | Answers from the three test rounds |
| `.claude/agents/skill-reviewer.md` | Read-only reviewer subagent run after every big change |
| `CLAUDE.md` | Commands, the citation contract, and working rules for developing the skill |

## Testing

The skill was developed with a test loop: subagents answer 20 questions using only the skill, a grader checks the answers against known facts and verifies every citation and quote against the cited text, and a separate reviewer agent checks each significant change.

| Round | Tuning questions | Held-out questions |
|---|---|---|
| 1 | 7/15 | not run |
| 2 | 15/15 | not run |
| 3 (final) | 12/15 | 4/5 |

The final run had the facts right in all 20 answers. The four strict-grading failures are one answer that left a quote without its own citation, and three cases where the grader was stricter than a human reader would be. See `CLAUDE.md` for the commands to rerun everything.

A separate **paraphrase test** checks whether word search misses questions worded differently from the text. It uses two long synthetic logs, one English and one Italian, and 16 questions, some asking in English about the Italian log. Word search alone, with each question as written, found the answering passage in its top 8 for 6 of 15 questions. The skill end to end, with Claude rewording its searches, answered 16/16. So the skill has no embedding search for now.

## Also in this repo: decision-log

A second skill, in `skill/decision-log/`. During a session Claude records each decision you make (what was chosen and why) in your project's `.claude/decisions.md`, along with facts that took real work to find (what was found, and the file, page or command it came from). A one-time hook then puts the active decisions and facts back into Claude's context after every `/compact` or auto-compaction, so nothing gets re-read or re-decided. A fact whose source file has changed since is marked, so Claude checks it again.

```powershell
Copy-Item -Recurse skill\decision-log "$HOME\.claude\skills\decision-log"
python "$HOME\.claude\skills\decision-log\scripts\install_hook.py" --dry-run   # then without --dry-run
```

Change an earlier decision with `log.py add "..." --why "..." --replaces D-003`; the old entry stays, marked as superseded. Tests: `python tests/decision_log/test_decision_log.py`.

## Also in this repo: placefinder

A third skill, in `skill/placefinder/`. Ask for *"the best barber shop in Monza near the park, open Saturday at 10, cheap"* and Claude turns it into parameters: what to look for, where, how far, minimum rating and reviews, price, opening day and time, and how much quality counts against distance. A script then fetches places from the Google Places API (New), filters and scores them, and Claude shows a ranked table with a Google Maps link for each place. Ratings are weighed by their number of reviews, so 5.0★ from 3 reviews doesn't beat 4.7★ from 800. Places with missing data (no price level, no opening hours) are kept and flagged, not silently dropped.

Price counts too: a small factor by default, more when you ask for cheap places or to sort by price. For petrol stations in Italy (*"benzinaio più economico vicino a Vimercate"*), prices come from the Ministry's free daily open data (Osservaprezzi carburanti): self-service petrol by default, or diesel, GPL or metano. Stations are ranked mostly by €/litre, then distance and Google rating, and prices older than 3 days are flagged. This mode needs no API key if you give the coordinates of the place.

It needs your own Google Places API key in the `GOOGLE_PLACES_API_KEY` environment variable (setup steps in `SKILL.md`). Google's free monthly allowance covers about 330 searches, and the script stops before going past it. Without a key, Claude can fall back to reading Google Maps in a browser, for about 10 places, with approximate results.

```powershell
Copy-Item -Recurse skill\placefinder "$HOME\.claude\skills\placefinder"
```

Tests (offline, no key needed): `python tests/placefinder/test_placefinder.py`. A parsing test set (`tests/placefinder/parsing.json`, graded by `check_parsing.py`) checks how well Claude turns requests in English and Italian into parameters.

## License

MIT, see [LICENSE](LICENSE). The test book in `testdata/` is *Pride and Prejudice* from Project Gutenberg, which is in the public domain in the United States; Project Gutenberg's own terms apply to their edition.
