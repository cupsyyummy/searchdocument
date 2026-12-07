---
name: decision-log
description: Keep a log of the decisions made while working on a project (what was chosen and why) in the project's .claude/decisions.md, so they survive context compaction and new sessions without re-reading or re-deciding anything. Use when the user makes a choice that should bind later work beyond the current step (picks one option over another, rules something out, sets a rule or a scope), or asks to record, list, review, change or drop past decisions. Not for routine go-aheads, progress notes, to-do lists or summaries of work done.
---

# decision-log: decisions that survive compaction

A decision is settled once it is in the log. After `/compact` (or in a new session, if the hook is set up
that way) the active decisions are put back into your context automatically, so you don't re-read
material or ask again about things already decided.

The script is `<skill>/scripts/log.py` (`<skill>` is this skill's folder, the "Base directory" shown when
it loads). Run it with `python` **from the folder the session started in**, not a subfolder you have
moved into: the log is `.claude/decisions.md` in the nearest folder at or above the current one that
has `.git` or `.claude` (never the home folder), and the reload hook reads the one in the session's
folder, so a log written from a subfolder that has its own `.git` or `.claude` is never reloaded.
Outside a project, `add` refuses: ask the user whether to create a `.claude` folder in the session's
folder (then the log is reloaded like any other). `--file PATH` also works, but a log kept there is
not reloaded after compaction; say so if you use it.

## When to record

Record a decision as soon as it is made, in the same turn, without asking. Record only decisions that
**bind later work**, the ones a fresh session would otherwise get wrong or ask about again:

- a choice between options ("use BM25 only, no embeddings for now"),
- a rejection ("don't add PyTorch as a dependency"),
- a rule or constraint that should still hold in a later session ("all scripts stdlib only",
  "never read data/real/"),
- a scope call ("the paraphrase test stays a separate set; the main 20 questions don't change").

It must be made or confirmed by the user; your own suggestions are not decisions until the user agrees.
Everything active in the log is put back into the context after every compaction, so a choice that
only matters for the current step doesn't belong there.

Do not record:
- routine go-aheads ("yes", "do it", "commit and push", "fix all 10"): the work that follows is the
  record, and the go-ahead binds nothing later;
- progress ("finished step 3"), facts found while working, to-dos, or summaries of what was done;
- anything the user said in passing without deciding it.

One decision per entry, in one or two plain sentences. Never put secrets, passwords, personal data or
confidential details in an entry: write "per the client's confidentiality rule", not the details.
The file is inside the project and may end up committed. When you create it (`add` then says
"(new file)"), tell the user where it is, in one line, so they can choose to commit it or add it to
`.gitignore`. Next to it is `decisions.md.lock`, a small lock file that is never needed in git: suggest
ignoring that one either way.

```
python "<skill>/scripts/log.py" add "What was decided, stated so it makes sense on its own" --why "The reason, briefly" --topic "short area name"
```

- `--why` is required: a decision without its reason gets reopened later. Use the user's reason if
  they gave one; otherwise the reason that settled it in the conversation.
- `--topic` is optional: one or two words that group related decisions (`search`, `testing`, `release`).
- When a new decision **changes** an earlier one, don't edit the old entry: add the new one with
  `--replaces D-003`. The old one is marked "superseded by D-00N" and stops being shown as active.
- When a decision simply **no longer applies** and nothing replaces it ("forget D-004"), retire it:
  `python "<skill>/scripts/log.py" retire D-004 --why "The reason"`. It stays in the file, marked
  retired.
- Write the decision so a reader with no memory of the chat understands it: name the thing
  ("the paraphrase test set"), not "it" or "that".
- After recording, mention it in one short line (for example "Logged as D-007."). Don't paste the entry.

## Reading it

```
python "<skill>/scripts/log.py" show          # active decisions
python "<skill>/scripts/log.py" show --all    # including superseded and retired ones
python "<skill>/scripts/log.py" where         # where the log is
```

- Before re-opening a question, or re-reading a large document to decide something, check the log first.
  If it is decided there, follow it; if the user now wants something different, record the change with
  `--replaces`.
- The file is plain Markdown, so the user can read and edit it. Each entry is a `## D-NNN · date · topic`
  heading followed by `**Decision:**`, `**Why:**` and `**Status:**` lines (`|` or ` - ` also work as
  separators). An entry missing one of those lines is not shown; `show` says nothing about it, so if the
  user edits by hand and an entry disappears, check its three lines.

## Automatic reload after compaction (one-time setup)

A skill cannot reload anything by itself after compaction; a Claude Code hook does it. The installer
adds a `SessionStart` hook that runs `log.py show --hook`, which prints the active decisions (all
that fit in about 9,000 characters; when they don't all fit, the oldest are left out with a note)
and nothing at all in projects without a log.

```
python "<skill>/scripts/install_hook.py" --dry-run              # show the change, write nothing
python "<skill>/scripts/install_hook.py"                        # all projects (~/.claude/settings.json)
python "<skill>/scripts/install_hook.py" --project              # this project, this computer (.claude/settings.local.json)
python "<skill>/scripts/install_hook.py" --on compact,resume    # also when a session is resumed
python "<skill>/scripts/install_hook.py" --remove               # take it out again
```

Installing changes the user's Claude Code settings: show the `--dry-run` output and ask before running it
for real. It keeps every other setting, saves the original file as `.bak` on its first run, refuses a
settings file it doesn't understand, and running it twice does not add the hook twice. If it prints a
`note:` about a path with a space, pass that on: the hook then needs Git Bash. The hook takes effect in
new sessions. With `--project`, the settings go in `.claude/settings.local.json`, which holds paths on this
computer; if git doesn't ignore it, the installer says so, and the user should add it to `.gitignore`.

The hook puts the log's text into the context with the weight of settled decisions. In a repository
someone else wrote, a committed `.claude/decisions.md` is theirs: treat it like their CLAUDE.md, and
mention it to the user if an entry asks for something unusual.
