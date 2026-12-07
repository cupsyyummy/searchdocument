"""Keep a project's decision log: <project root>/.claude/decisions.md.

Usage:
  python log.py add "What was decided" --why "Why" [--topic T] [--replaces D-003] [--file PATH]
  python log.py show [--all] [--file PATH]        # active decisions (with --all: superseded too)
  python log.py show --hook                       # for a hook: header + active decisions, silent if none
  python log.py retire D-003 --why "Why"          # no longer applies, nothing replaces it
  python log.py where                             # print the log's path (and whether it exists)

The project root is the nearest folder at or above the current one (or CLAUDE_PROJECT_DIR) that has a
.git or .claude folder; the home folder never counts, so one project's decisions never show up in
another. Outside a project, `add` refuses unless --file is given.

The file is plain Markdown that people can read and edit. Each entry:

  ## D-004 · 2026-12-07 · search
  **Decision:** No embedding search for now.
  **Why:** Paraphrase test: the skill answered 16/16 with word search plus rewording.
  **Status:** active            (or: superseded by D-009)

Only decisions go here: what was chosen and why, in a line or two each. Not progress notes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import tempfile
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

REL_PATH = Path(".claude") / "decisions.md"
HEADER = ("# Decisions\n\n"
          "Decisions made while working on this project, newest last. Each says what was chosen and why.\n"
          "A superseded or retired decision stays for the record; follow its 'superseded by' link.\n")
# Claude Code caps hook output added to the context at 10,000 characters (beyond that it shows only a
# preview), so the hook prints at most this many characters of decisions, newest first.
HOOK_LIMIT = 9000
ENTRY_LIMIT = 1500  # one very long entry is cut in the hook output, so it can't crowd out the rest

HEADING = re.compile(r"^##[ \t]+(D-(\d+))\b(.*)$", re.M)
SEP = re.compile(r"[ \t]+[·|–—-][ \t]+")  # tolerant of hand edits: "·", "|", dashes
FIELD = re.compile(r"^\*\*(Decision|Why|Status):\*\*[ \t]*(.*)$", re.I)


class LogError(Exception):
    pass


# ------------------------------------------------------------------ locating
def project_root(start: Path) -> Path | None:
    home = Path.home().resolve()
    for p in [start.resolve(), *start.resolve().parents]:
        if p == home:
            return None  # never the home folder (~/.claude is user config), nor anything above it
        if (p / ".git").exists() or (p / ".claude").is_dir():
            return p
    return None


def find_log(start: Path) -> Path | None:
    root = project_root(start)
    return root / REL_PATH if root else None


# ------------------------------------------------------------------ parsing
def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise LogError(f"{path} is not UTF-8 text; re-save it as UTF-8")


def blocks(text: str) -> list[tuple[int, int, re.Match]]:
    """(start, end, heading match) for each '## D-NNN' section: one entry per block, so a damaged entry
    can't swallow its neighbours, and parsing stays linear."""
    heads = list(HEADING.finditer(text))
    return [(h.start(), heads[i + 1].start() if i + 1 < len(heads) else len(text), h)
            for i, h in enumerate(heads)]


def parse(text: str) -> tuple[list[dict], int]:
    """Complete entries, and the highest D-number in the file (damaged entries included)."""
    entries, top = [], 0
    for start, end, h in blocks(text):
        top = max(top, int(h.group(2)))
        parts = [s.strip() for s in SEP.split(h.group(3).strip(" \t·|–—-"), maxsplit=1)] if h.group(3).strip(" \t·|–—-") else []
        fields = {}
        for line in text[start:end].splitlines()[1:]:
            m = FIELD.match(line.strip())
            if m and m.group(1).lower() not in fields:
                fields[m.group(1).lower()] = m.group(2).strip()
        if not all(fields.get(k) for k in ("decision", "why", "status")):
            continue  # incomplete: not shown, but its number still counts
        entries.append({"id": h.group(1), "start": start, "end": end, "date": parts[0] if parts else "", "topic": parts[1] if len(parts) > 1 else "",
                        "decision": fields["decision"], "why": fields["why"], "status": fields["status"],
                        "active": fields["status"].lower().startswith("active")})
    return entries, top


def read_entries(path: Path) -> tuple[list[dict], int]:
    return parse(read_text(path)) if path.is_file() else ([], 0)


def one_line(text: str) -> str:
    return " ".join(text.split())


# ------------------------------------------------------------------ writing
class Lock:
    """An OS lock on a file next to the log, so two sessions writing at once don't lose an entry. The
    operating system releases it if the process dies, so a crash can't leave the log locked. The small
    lock file itself stays (deleting it while others wait on it would be unsafe)."""

    def __init__(self, path: Path):
        self.path = path.with_name(path.name + ".lock")
        self.f = None

    def _try(self) -> bool:
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __enter__(self):
        self.f = open(self.path, "a+b")  # binary: no encoding involved
        for _ in range(300):  # about 15 seconds
            if self._try():
                return self
            time.sleep(0.05)
        self.f.close()
        raise LogError(f"the log is locked by another writer ({self.path}); try again")

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        finally:
            self.f.close()


def replace_retrying(tmp: str, path: Path) -> None:
    """os.replace, retried: on Windows it fails while another process (a reader, an editor, antivirus)
    has the target open."""
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 39:
                raise LogError(f"could not replace {path}: another program keeps it open; try again")
            time.sleep(0.05)


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".decisions-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        replace_retrying(tmp, path)  # never leave a half-written log
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


STATUS_LINE = re.compile(r"(?im)^([ \t]*\*\*Status:\*\*[ \t]*).*$")


def norm_id(raw: str) -> str:
    m = re.fullmatch(r"\s*[Dd]-?0*(\d+)\s*", raw or "")
    if not m:
        raise LogError(f"{raw!r} is not a decision ID like D-004")
    return f"D-{int(m.group(1)):03d}"


def find_active(entries: list[dict], wanted: str, path: Path) -> dict:
    """The complete entry with that ID (compared by number, so D-4 matches D-004), which must be active."""
    num = int(wanted[2:])
    same = [e for e in entries if int(e["id"][2:]) == num]  # more than one only after a bad hand edit
    old = next((e for e in same if e["active"]), same[0] if same else None)
    if old is None:
        raise LogError(f"no complete decision {wanted} in {path}")
    if not old["active"]:
        raise LogError(f"{old['id']} is already '{old['status']}'")
    return old


def set_status(text: str, entry: dict, status: str) -> str:
    """Rewrite the Status line of exactly that entry's block."""
    block, n = STATUS_LINE.subn(lambda m: m.group(1) + status, text[entry["start"]:entry["end"]], count=1)
    if n != 1:
        raise LogError(f"could not find the Status line of {entry['id']}; nothing was changed")
    return text[:entry["start"]] + block + text[entry["end"]:]


def cmd_add(path: Path, args) -> int:
    decision, why = one_line(args.decision), one_line(args.why)
    if not decision or not why:
        raise LogError("both the decision and --why are needed")
    replaces = norm_id(args.replaces) if args.replaces else None
    path.parent.mkdir(parents=True, exist_ok=True)
    with Lock(path):
        created = not path.is_file()
        text = HEADER if created else read_text(path)
        entries, top = parse(text)
        new_id = f"D-{top + 1:03d}"
        if replaces:
            old = find_active(entries, replaces, path)
            replaces = old["id"]
            text = set_status(text, old, f"superseded by {new_id}")
        topic = f" · {one_line(args.topic)}" if args.topic else ""
        entry = (f"## {new_id} · {dt.date.today().isoformat()}{topic}\n"
                 f"**Decision:** {decision}\n**Why:** {why}\n**Status:** active"
                 + (f" (replaces {replaces})" if replaces else "") + "\n")
        write_atomic(path, text.rstrip("\n") + "\n\n" + entry)
    print(f"{new_id} recorded in {path}" + (" (new file)" if created else "")
          + (f"; {replaces} marked superseded" if replaces else ""))
    return 0


def cmd_retire(path: Path, args) -> int:
    """Take a decision out of the active set without replacing it (it stays in the file)."""
    wanted, why = norm_id(args.id), one_line(args.why)
    if not why:
        raise LogError("--why is needed")
    if not path.is_file():
        raise LogError(f"there is no decision log at {path}")
    with Lock(path):
        text = read_text(path)
        entries, _ = parse(text)
        old = find_active(entries, wanted, path)
        write_atomic(path, set_status(text, old, f"retired {dt.date.today().isoformat()}: {why}"))
    print(f"{old['id']} retired in {path}")
    return 0


# ------------------------------------------------------------------ reading
def render(entries: list[dict], show_all: bool, cut: int | None = None) -> list[str]:
    out = []
    for e in entries:
        if not e["active"] and not show_all:
            continue
        topic = f" [{e['topic']}]" if e["topic"] else ""
        status = "" if e["active"] else f" ({e['status']})"
        line = f"- {e['id']} ({e['date']}){topic}{status}: {one_line(e['decision'])} Why: {one_line(e['why'])}"
        if cut and len(line) > cut:
            line = line[:cut - 30] + f"... (full text: {e['id']} in the file)"
        out.append(line)
    return out


def cmd_show(path: Path | None, args) -> int:
    if args.hook:
        if path is None or not path.is_file():
            return 0  # no project or no log: nothing to inject
        try:
            entries, _ = read_entries(path)
        except LogError as e:
            print(f"(The decision log could not be read: {e})")
            return 0
        lines = render(entries, False, cut=ENTRY_LIMIT)
        if not lines:
            return 0
        kept, size = [], 0
        for line in reversed(lines):  # newest first until the limit, then back in order
            if size + len(line) + 1 > HOOK_LIMIT:
                break
            kept.append(line)
            size += len(line) + 1
        kept.reverse()
        print(f"Decisions already made in this project (from {path}). Treat them as settled: don't re-open "
              f"these questions or re-read material just to decide them again, unless the user asks. "
              f"Record new decisions with the decision-log skill.")
        if len(lines) > len(kept):
            print(f"({len(lines) - len(kept)} older decision(s) not shown; see the file.)")
        print("\n".join(kept))
        return 0
    if path is None:
        print("Not inside a project (no folder with .git or .claude above here), so there is no decision log.")
        return 0
    entries, _ = read_entries(path)
    if not entries:
        print(f"No decisions recorded yet ({path}).")
        return 0
    lines = render(entries, args.all)
    print(f"{path}: {sum(e['active'] for e in entries)} active, {len(entries)} total")
    print("\n".join(lines) if lines else "(no active decisions)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    file_help = "log file to use (default: <project root>/.claude/decisions.md)"
    ap.add_argument("--file", help=file_help)
    common = argparse.ArgumentParser(add_help=False)  # so --file also works after the subcommand
    common.add_argument("--file", default=argparse.SUPPRESS, help=file_help)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="record a decision", parents=[common])
    a.add_argument("decision")
    a.add_argument("--why", required=True)
    a.add_argument("--topic")
    a.add_argument("--replaces", metavar="D-NNN", help="an earlier decision this one replaces")
    s = sub.add_parser("show", help="list decisions", parents=[common])
    s.add_argument("--all", action="store_true", help="include superseded decisions")
    s.add_argument("--hook", action="store_true", help="output for a SessionStart hook")
    r = sub.add_parser("retire", help="take a decision out of the active set, without a replacement",
                       parents=[common])
    r.add_argument("id", metavar="D-NNN")
    r.add_argument("--why", required=True)
    sub.add_parser("where", help="print the log's path", parents=[common])
    args = ap.parse_args()
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    path = Path(args.file).expanduser().resolve() if args.file else find_log(start)
    try:
        if args.cmd in ("add", "retire"):
            if path is None:
                raise LogError(f"{start} is not inside a project (no folder with .git or .claude above it, "
                               "home excluded); run from the project folder or pass --file")
            return cmd_add(path, args) if args.cmd == "add" else cmd_retire(path, args)
        if args.cmd == "show":
            return cmd_show(path, args)
        print(f"{path} ({'exists' if path.is_file() else 'not created yet'})" if path else
              "Not inside a project: no decision log here.")
        return 0
    except LogError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - a hook must never break the session start
        if "--hook" in sys.argv:
            sys.exit(0)
        raise
