"""Keep a project's decision log: <project root>/.claude/decisions.md. It holds decisions and facts.

Usage:
  python log.py add "What was decided" --why "Why" [--topic T] [--replaces D-003] [--file PATH]
  python log.py fact "What was found" --source "Where" [--topic T] [--replaces F-002] [--file PATH]
  python log.py show [--all] [--file PATH]        # active entries (with --all: superseded/retired too)
  python log.py show --hook                       # for a hook: active decisions, then facts; silent if none
  python log.py retire D-003 --why "Why"          # no longer applies, nothing replaces it (F-NNN too)
  python log.py where                             # print the log's path (and whether it exists)

The project root is the nearest folder at or above the current one (or CLAUDE_PROJECT_DIR) that has a
.git or .claude folder; the home folder never counts, so one project's decisions never show up in
another. Outside a project, `add` refuses unless --file is given.

The file is plain Markdown that people can read and edit. Each entry:

  ## D-004 · 2026-12-07 · search
  **Decision:** No embedding search for now.
  **Why:** Paraphrase test: the skill answered 16/16 with word search plus rewording.
  **Status:** active            (or: superseded by D-009)

  ## F-002 · 2026-12-10 · fuel
  **Fact:** The Ministry's fuel CSVs are unquoted and "|" can appear inside station names.
  **Source:** scratchpad copy of anagrafica_impianti_attivi.csv
  **Status:** active

Decisions say what was chosen and why; facts say what was found and where, so it needn't be found again.
Neither is for progress notes. A fact whose source is a file changed since the fact's date is marked so.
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
          "Decisions (D-) and facts (F-) recorded while working on this project, newest last. A decision says\n"
          "what was chosen and why; a fact says what was found and where. A superseded or retired entry stays\n"
          "for the record; follow its 'superseded by' link.\n")
KINDS = {"D": ("decision", "why"), "F": ("fact", "source")}  # the main field and the second field
# Claude Code caps hook output added to the context at 10,000 characters (beyond that it shows only a
# preview), so the hook prints at most this many characters in all: decisions first, then facts,
# newest first within each.
HOOK_LIMIT = 9000
ENTRY_LIMIT = 1500  # one very long entry is cut in the hook output, so it can't crowd out the rest

HEADING = re.compile(r"^##[ \t]+(([DdFf])-(\d+))\b(.*)$", re.M)
SOURCE_CHECK_SECONDS = 1.0  # all source checks together, so a slow disk can't hold up session start
SEP = re.compile(r"[ \t]+[·|–—-][ \t]+")  # tolerant of hand edits: "·", "|", dashes
FIELD = re.compile(r"^\*\*(Decision|Fact|Why|Source|Status):\*\*[ \t]*(.*)$", re.I)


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
    """(start, end, heading match) for each '## D-NNN' / '## F-NNN' section: one entry per block, so a damaged entry
    can't swallow its neighbours, and parsing stays linear."""
    heads = list(HEADING.finditer(text))
    return [(h.start(), heads[i + 1].start() if i + 1 < len(heads) else len(text), h)
            for i, h in enumerate(heads)]


def parse(text: str) -> tuple[list[dict], dict]:
    """Complete entries, and the highest number of each kind in the file (damaged entries included)."""
    entries, top = [], {k: 0 for k in KINDS}
    for start, end, h in blocks(text):
        kind = h.group(2).upper()
        top[kind] = max(top[kind], int(h.group(3)))
        main, second = KINDS[kind]
        rest = h.group(4).strip(" \t·|–—-")
        parts = [s.strip() for s in SEP.split(rest, maxsplit=1)] if rest else []
        fields = {}
        for line in text[start:end].splitlines()[1:]:
            m = FIELD.match(line.strip())
            if m and m.group(1).lower() not in fields:
                fields[m.group(1).lower()] = m.group(2).strip()
        if not all(fields.get(k) for k in (main, second, "status")):
            continue  # incomplete: not shown, but its number still counts
        entries.append({"id": h.group(1).upper(), "kind": kind, "start": start, "end": end,
                        "date": parts[0] if parts else "", "topic": parts[1] if len(parts) > 1 else "",
                        "text": fields[main], "extra": fields[second], "status": fields["status"],
                        "active": fields["status"].lower().startswith("active")})
    return entries, top


def read_entries(path: Path) -> tuple[list[dict], dict]:
    return parse(read_text(path)) if path.is_file() else ([], {k: 0 for k in KINDS})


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


def norm_id(raw: str, kind: str | None = None) -> str:
    m = re.fullmatch(r"\s*([DdFf])-?0*(\d+)\s*", raw or "")
    if not m:
        raise LogError(f"{raw!r} is not an ID like D-004 (a decision) or F-002 (a fact)")
    got = m.group(1).upper()
    if kind and got != kind:
        raise LogError(f"{raw!r} is a {KINDS[got][0]}; a {KINDS[kind][0]} can only replace a "
                       f"{KINDS[kind][0]} ({kind}-NNN)")
    return f"{got}-{int(m.group(2)):03d}"


def find_active(entries: list[dict], wanted: str, path: Path) -> dict:
    """The complete entry with that ID (compared by number, so D-4 matches D-004), which must be active."""
    kind, num = wanted[0], int(wanted[2:])
    same = [e for e in entries if e["kind"] == kind and int(e["id"][2:]) == num]  # >1 only after bad edits
    old = next((e for e in same if e["active"]), same[0] if same else None)
    if old is None:
        raise LogError(f"no complete {KINDS[kind][0]} {wanted} in {path}")
    if not old["active"]:
        raise LogError(f"{old['id']} is already '{old['status']}'")
    return old


def set_status(text: str, entry: dict, status: str) -> str:
    """Rewrite the Status line of exactly that entry's block."""
    block, n = STATUS_LINE.subn(lambda m: m.group(1) + status, text[entry["start"]:entry["end"]], count=1)
    if n != 1:
        raise LogError(f"could not find the Status line of {entry['id']}; nothing was changed")
    return text[:entry["start"]] + block + text[entry["end"]:]


def cmd_add(path: Path, args, kind: str = "D") -> int:
    main, second = KINDS[kind]
    body, extra = one_line(getattr(args, main)), one_line(getattr(args, second))
    if not body or not extra:
        raise LogError(f"both the {main} and --{second} are needed")
    replaces = norm_id(args.replaces, kind) if args.replaces else None
    path.parent.mkdir(parents=True, exist_ok=True)
    with Lock(path):
        created = not path.is_file()
        text = HEADER if created else read_text(path)
        entries, top = parse(text)
        new_id = f"{kind}-{top[kind] + 1:03d}"
        if replaces:
            old = find_active(entries, replaces, path)
            replaces = old["id"]
            text = set_status(text, old, f"superseded by {new_id}")
        topic = f" · {one_line(args.topic)}" if args.topic else ""
        # a fact keeps the time too, so a change to its source later that day is still noticed
        when = (dt.datetime.now().isoformat(sep=" ", timespec="seconds") if kind == "F"
                else dt.date.today().isoformat())
        entry = (f"## {new_id} · {when}{topic}\n"
                 f"**{main.title()}:** {body}\n**{second.title()}:** {extra}\n**Status:** active"
                 + (f" (replaces {replaces})" if replaces else "") + "\n")
        write_atomic(path, text.rstrip("\n") + "\n\n" + entry)
    print(f"{new_id} recorded in {path}" + (" (new file)" if created else "")
          + (f"; {replaces} marked superseded" if replaces else ""))
    return 0


def cmd_retire(path: Path, args) -> int:
    """Take an entry out of the active set without replacing it (it stays in the file)."""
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
def recorded_at(date: str) -> dt.datetime | None:
    """When an entry was recorded: its time if it has one, else the end of its day."""
    date = date.strip()
    try:
        return dt.datetime.fromisoformat(date[:19])
    except ValueError:
        pass
    try:
        return dt.datetime.combine(dt.date.fromisoformat(date[:10]), dt.time.max)
    except ValueError:
        return None


def source_changed(source: str, date: str, root: Path, deadline: float) -> bool:
    """Whether a file inside the project named in a fact's source was modified after the fact was
    recorded. Only relative paths inside the project are looked at (never absolute, network or '..'
    paths), and nothing is checked once the deadline (time.monotonic()) has passed."""
    when = recorded_at(date)
    if when is None:
        return False
    for tok in [source.strip()] + source.replace(",", " ").split()[:8]:
        if time.monotonic() > deadline:
            return False
        tok = re.sub(r"(?::\d+(?:-\d+)?)+$", "", tok.strip("`'\"()[];."))  # file.py:12, :12:5, :10-20
        if not tok or "://" in tok or tok[0] in "/\\~" or re.match(r"[A-Za-z]:", tok):
            continue
        parts = re.split(r"[\\/]", tok)
        if ".." in parts or (len(parts) == 1 and not re.search(r"\.\w{1,5}$", tok)):
            continue
        try:
            f = root / tok
            if f.is_file() and dt.datetime.fromtimestamp(f.stat().st_mtime) > when:
                return True
        except (OSError, ValueError):
            continue
    return False


def render_one(e: dict, cut: int | None = None, root: Path | None = None, deadline: float = 0.0) -> str:
    topic = f" [{e['topic']}]" if e["topic"] else ""
    status = "" if e["active"] else f" ({e['status']})"
    label = "Why" if e["kind"] == "D" else "Source"
    line = f"- {e['id']} ({e['date']}){topic}{status}: {one_line(e['text'])} {label}: {one_line(e['extra'])}"
    if cut and len(line) > cut:
        line = line[:cut - 30] + f"... (full text: {e['id']} in the file)"
    if e["kind"] == "F" and e["active"] and root and source_changed(e["extra"], e["date"], root, deadline):
        line += " (source changed since)"
    return line


def render(entries: list[dict], show_all: bool, root: Path | None = None) -> list[str]:
    deadline = time.monotonic() + 3 * SOURCE_CHECK_SECONDS
    return [render_one(e, root=root, deadline=deadline) for e in entries if e["active"] or show_all]


def log_root(path: Path) -> Path:
    return path.parent.parent if path.parent.name == ".claude" else path.parent


def fit(entries: list[dict], budget: int, root: Path | None, deadline: float) -> tuple[list[str], int]:
    """Lines for the newest active entries that fit in budget characters, in their original order, and
    how many active entries were left out. Lines are made newest first, so sources are checked only for
    entries that are shown."""
    active = [e for e in entries if e["active"]]
    kept, size = [], 0
    for e in reversed(active):
        line = render_one(e, cut=ENTRY_LIMIT, root=root, deadline=deadline)
        if size + len(line) + 1 > budget:
            break
        kept.append(line)
        size += len(line) + 1
    return kept[::-1], len(active) - len(kept)


DECISIONS_INTRO = ("Decisions already made in this project (from {path}). Treat them as settled: don't re-open "
                   "these questions or re-read material just to decide them again, unless the user asks. "
                   "Record new decisions with the decision-log skill.")
FACTS_INTRO = ("Facts found earlier in this project (same file). Each was true on its date: use it instead of "
               "re-reading or re-running its source, but check the source first if it is marked 'source "
               "changed since' or the answer depends on it being current. Record new facts with the "
               "decision-log skill.")


def cmd_show(path: Path | None, args) -> int:
    if args.hook:
        if path is None or not path.is_file():
            return 0  # no project or no log: nothing to inject
        try:
            entries, _ = read_entries(path)
        except LogError as e:
            print(f"(The decision log could not be read: {e})")
            return 0
        root = log_root(path)
        deadline = time.monotonic() + SOURCE_CHECK_SECONDS
        out, budget = [], HOOK_LIMIT
        for kind, intro, what in (("D", DECISIONS_INTRO.format(path=path), "decision"),
                                  ("F", FACTS_INTRO, "fact")):
            group = [e for e in entries if e["kind"] == kind]
            if not any(e["active"] for e in group):
                continue
            note_room = 70  # "(N older ... not shown; see the file.)"
            if budget < len(intro) + note_room + 200:
                out.append(f"(The {what}s in the log are not shown: no room left; see {path}.)")
                break
            budget -= len(intro) + note_room + 2
            kept, left_out = fit(group, budget, root if kind == "F" else None, deadline)
            budget -= sum(len(x) + 1 for x in kept)
            out.append(intro)
            if left_out:
                out.append(f"({left_out} older {what}(s) not shown; see the file.)")
            out.extend(kept)
        if not out:
            return 0
        print("\n".join(out))
        return 0
    if path is None:
        print("Not inside a project (no folder with .git or .claude above here), so there is no decision log.")
        return 0
    entries, _ = read_entries(path)
    if not entries:
        print(f"Nothing recorded yet ({path}).")
        return 0
    root = log_root(path)
    nd = sum(e["active"] for e in entries if e["kind"] == "D")
    nf = sum(e["active"] for e in entries if e["kind"] == "F")
    print(f"{path}: {nd} active decision(s), {nf} active fact(s), {len(entries)} entries in all")
    for kind, title in (("D", "Decisions"), ("F", "Facts")):
        lines = render([e for e in entries if e["kind"] == kind], args.all, root=root)
        if lines:
            print(f"{title}:\n" + "\n".join(lines))
    if not nd and not nf and not args.all:
        print("(no active entries)")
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
    f = sub.add_parser("fact", help="record a fact found while working", parents=[common])
    f.add_argument("fact")
    f.add_argument("--source", required=True, help="where it was found: a file, a URL, a command")
    f.add_argument("--topic")
    f.add_argument("--replaces", metavar="F-NNN", help="an earlier fact this one corrects or updates")
    s = sub.add_parser("show", help="list decisions and facts", parents=[common])
    s.add_argument("--all", action="store_true", help="include superseded and retired entries")
    s.add_argument("--hook", action="store_true", help="output for a SessionStart hook")
    r = sub.add_parser("retire", help="take an entry out of the active set, without a replacement",
                       parents=[common])
    r.add_argument("id", metavar="D-NNN|F-NNN")
    r.add_argument("--why", required=True)
    sub.add_parser("where", help="print the log's path", parents=[common])
    args = ap.parse_args()
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    path = Path(args.file).expanduser().resolve() if args.file else find_log(start)
    try:
        if args.cmd in ("add", "fact", "retire"):
            if path is None:
                raise LogError(f"{start} is not inside a project (no folder with .git or .claude above it, "
                               "home excluded); run from the project folder or pass --file")
            if args.cmd == "retire":
                return cmd_retire(path, args)
            return cmd_add(path, args, "D" if args.cmd == "add" else "F")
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
