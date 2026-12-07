"""Add (or remove) the Claude Code hook that reloads the decision log after compaction.

Usage:
  python install_hook.py [--project] [--on compact,resume] [--dry-run] [--remove]

Writes a SessionStart hook into ~/.claude/settings.json (default: all projects) or, with --project,
into <project root>/.claude/settings.local.json (this project, on this computer only: the command holds
paths on your machine, so it doesn't belong in the shared, usually committed settings.json).
The hook runs `log.py show --hook`, whose output Claude Code adds to the context; in projects without a
decision log it prints nothing.

Every other setting is kept; the first run saves the original file as <name>.bak (later runs keep that
first backup); the hook is never added twice. Refuses to touch a settings file it doesn't understand.
Takes effect in new sessions.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

LOG_SCRIPT = Path(__file__).resolve().parent / "log.py"
SIGNATURE = "show --hook"  # with "log.py" and "decision-log", how this skill's hook is recognised
MATCHERS = {"startup", "resume", "clear", "compact", "fork"}


def python_word() -> tuple[str, str | None]:
    """The program part of the command, plus a warning if it only works in one shell. Claude Code on
    Windows runs hooks in Git Bash when installed, else PowerShell: a quoted first word works in bash
    but is not run as a program in PowerShell, so prefer a bare name found on PATH."""
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found and Path(found).resolve() == Path(sys.executable).resolve():
            return name, None
    exe = Path(sys.executable).as_posix()
    if " " not in exe:
        return exe, None
    return f'"{exe}"', ("this Python's path contains a space, so the hook command only works when Claude Code "
                        "runs hooks in Git Bash (its default on Windows when Git Bash is installed), not in "
                        "PowerShell")


def hook_command() -> tuple[str, str | None]:
    prog, warning = python_word()
    script = LOG_SCRIPT.as_posix()
    script = f'"{script}"' if " " in script else script  # quoting a later word is fine in both shells
    return f"{prog} {script} {SIGNATURE}", warning


def is_ours(hook) -> bool:
    if not isinstance(hook, dict):
        return False
    cmd = str(hook.get("command", "")).replace("\\", "/")
    return SIGNATURE in cmd and "/decision-log/" in cmd and "log.py" in cmd


def project_root(start: Path) -> Path | None:
    home = Path.home().resolve()
    for p in [start.resolve(), *start.resolve().parents]:
        if p == home:
            return None
        if (p / ".git").exists() or (p / ".claude").is_dir():
            return p
    return None


def git_ignores(path: Path) -> bool:
    """True if git ignores the path, or the folder isn't a git repository, or git isn't available."""
    try:
        r = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=path.parent,
                           capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    return r.returncode != 1  # 0: ignored; 1: not ignored; 128: not a repository


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", action="store_true",
                    help="this project only (.claude/settings.local.json) instead of ~/.claude/settings.json")
    ap.add_argument("--on", default="compact",
                    help=f"when to reload, comma-separated: {', '.join(sorted(MATCHERS))} (default: compact)")
    ap.add_argument("--dry-run", action="store_true", help="print the new settings, write nothing")
    ap.add_argument("--remove", action="store_true", help="remove the hook")
    args = ap.parse_args()

    events = list(dict.fromkeys(e.strip() for e in args.on.split(",") if e.strip()))
    if not events or any(e not in MATCHERS for e in events):
        print(f"error: --on takes {', '.join(sorted(MATCHERS))}; got {args.on!r}", file=sys.stderr)
        return 2

    if args.project:
        start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
        root = project_root(start)
        if root is None:
            print(f"error: {start} is not inside a project (no folder with .git or .claude above it)", file=sys.stderr)
            return 2
        settings_path = root / ".claude" / "settings.local.json"
    else:
        settings_path = Path.home() / ".claude" / "settings.json"
    # a symlinked settings file (dotfiles) is edited where it really lives, not replaced by a plain copy
    settings_path = settings_path.resolve()

    settings = {}
    if settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8-sig") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            print(f"error: {settings_path} is not valid JSON ({e}); fix it first, nothing was changed", file=sys.stderr)
            return 2
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    groups = hooks.get("SessionStart", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        print(f"error: {settings_path} has a shape this installer doesn't recognise (expected an object with "
              f"\"hooks\": {{\"SessionStart\": [...]}}); nothing was changed. Add the hook by hand.", file=sys.stderr)
        return 2

    kept = []  # every group as it was, minus this skill's hook; other people's entries are never altered
    for g in groups:
        if isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(is_ours(h) for h in g["hooks"]):
            rest = [h for h in g["hooks"] if not is_ours(h)]
            if rest:
                kept.append({**g, "hooks": rest})
        else:
            kept.append(g)
    warning = None
    if not args.remove:
        command, warning = hook_command()
        kept.append({"matcher": "|".join(events),
                     "hooks": [{"type": "command", "command": command, "timeout": 30}]})
    if kept:
        hooks["SessionStart"] = kept
    else:
        hooks.pop("SessionStart", None)
    if hooks:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)

    new_text = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    if warning:
        print(f"note: {warning}", file=sys.stderr)
    if args.dry_run:
        print(f"would write {settings_path}:\n{new_text}")
        return 0
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    backup = settings_path.with_name(settings_path.name + ".bak")
    if settings_path.is_file() and not backup.exists():
        shutil.copy2(settings_path, backup)  # the original; later runs don't overwrite it
    fd, tmp = tempfile.mkstemp(dir=settings_path.parent, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        for attempt in range(40):  # on Windows this fails while an editor or antivirus has the file open
            try:
                os.replace(tmp, settings_path)
                break
            except PermissionError:
                if attempt == 39:
                    print(f"error: {settings_path} is held open by another program; nothing was changed",
                          file=sys.stderr)
                    return 2
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    action = "removed from" if args.remove else f"added to (on: {', '.join(events)})"
    print(f"decision-log hook {action} {settings_path}. Takes effect in new sessions.")
    if args.project and not args.remove and not git_ignores(settings_path):
        print(f"note: {settings_path.name} holds paths on this computer; add it to .gitignore if the project "
              f"is shared")
    return 0


if __name__ == "__main__":
    sys.exit(main())
