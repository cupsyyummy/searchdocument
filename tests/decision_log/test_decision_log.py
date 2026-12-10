"""Tests for skill/decision-log: python tests/decision_log/test_decision_log.py

Everything runs in temporary folders (HOME/USERPROFILE are pointed at one), so no real settings or
logs are touched.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "skill" / "decision-log" / "scripts"


def entry(n, text, why="w", status="active", date="2026-01-01"):
    return f"## D-{n:03d} · {date}\n**Decision:** {text}\n**Why:** {why}\n**Status:** {status}\n\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.proj = self.tmp / "proj"
        (self.home / ".claude").mkdir(parents=True)
        (self.proj / ".git").mkdir(parents=True)
        (self.proj / "sub" / "deep").mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        self.logfile = self.proj / ".claude" / "decisions.md"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, name, *args, cwd=None, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=cwd or self.proj,
                              env=env or self.env, capture_output=True, text=True, encoding="utf-8")

    def log(self, *args, **kw):
        return self.run_script("log.py", *args, **kw)

    def write_log(self, text, path=None):
        path = path or self.logfile
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


class LogTests(Base):
    def test_add_creates_log_at_project_root_from_subfolder(self):
        r = self.log("add", "Use BM25 only", "--why", "Paraphrase test passed 16/16", "--topic", "search",
                     cwd=self.proj / "sub" / "deep")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(self.logfile.read_text(encoding="utf-8"),
                         r"## D-001 · \d{4}-\d\d-\d\d · search\n\*\*Decision:\*\* Use BM25 only\n"
                         r"\*\*Why:\*\* Paraphrase test passed 16/16\n\*\*Status:\*\* active")

    def test_ids_increase_and_supersede(self):
        self.log("add", "First", "--why", "a")
        self.log("add", "Second", "--why", "b")
        r = self.log("add", "Third replaces first", "--why", "c", "--replaces", "D-001")
        self.assertIn("D-003", r.stdout)
        text = self.logfile.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?s)## D-001 · .*?\*\*Status:\*\* superseded by D-003")
        self.assertIn("**Status:** active (replaces D-001)", text)
        shown = self.log("show").stdout
        self.assertNotIn("First", shown)
        self.assertIn("Second", shown)
        self.assertIn("First", self.log("show", "--all").stdout)

    def test_replaces_unknown_or_superseded_fails_without_writing(self):
        self.log("add", "One", "--why", "a")
        self.log("add", "Two", "--why", "b", "--replaces", "D-001")
        before = self.logfile.read_text(encoding="utf-8")
        self.assertEqual(self.log("add", "X", "--why", "b", "--replaces", "D-009").returncode, 2)
        r = self.log("add", "Y", "--why", "c", "--replaces", "D-001")  # already superseded by D-002
        self.assertEqual(r.returncode, 2)
        self.assertIn("superseded by D-002", r.stderr)
        self.assertEqual(before, self.logfile.read_text(encoding="utf-8"))

    def test_why_is_required_and_text_is_one_line(self):
        self.assertNotEqual(self.log("add", "No reason").returncode, 0)
        self.log("add", "Multi\nline   text", "--why", "because\n  yes")
        self.assertIn("**Decision:** Multi line text\n**Why:** because yes\n", self.logfile.read_text(encoding="utf-8"))

    def test_non_ascii(self):
        self.log("add", "Usare il registro «Val Sorna»", "--why", "è più chiaro — davvero")
        self.assertIn("«Val Sorna»", self.log("show").stdout)

    def test_hook_silent_without_log_and_with_only_superseded(self):
        r = self.log("show", "--hook")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.write_log(entry(1, "Old", status="superseded by D-002"))
        r = self.log("show", "--hook")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_hook_output_and_limit(self):
        self.write_log("# Decisions\n\n" + "".join(entry(i, f"Decision number {i} " + "x" * 60, "y" * 30)
                                                  for i in range(1, 401)))
        out = self.log("show", "--hook").stdout
        self.assertLess(len(out), 10000)  # Claude Code's cap on injected hook output
        self.assertIn("Decisions already made in this project", out)
        self.assertIn("Decision number 400", out)  # newest kept
        self.assertNotIn("Decision number 1 ", out)
        self.assertRegex(out, r"\(\d+ older decision\(s\) not shown")

    def test_one_huge_entry_is_cut_not_dropped(self):
        self.write_log(entry(1, "Small one") + entry(2, "Huge " + "z" * 20000))
        out = self.log("show", "--hook").stdout
        self.assertLess(len(out), 10000)
        self.assertIn("Small one", out)
        self.assertIn("(full text: D-002 in the file)", out)

    def test_hook_uses_claude_project_dir(self):
        self.log("add", "Keep it", "--why", "a")
        out = self.log("show", "--hook", cwd=self.tmp, env={**self.env, "CLAUDE_PROJECT_DIR": str(self.proj)}).stdout
        self.assertIn("Keep it", out)

    def test_hand_edited_entries(self):
        # CRLF, a blank line inside an entry, "|" and " - " separators, capitalised status
        self.write_log("# Decisions\r\n\r\n##  D-007 | 2026-01-02\r\n\r\n**Decision:**  Edited by hand\r\n"
                       "**Why:** a person wrote it\r\n**Status:** active\r\n\r\n"
                       "## D-008 - 2026-01-03 - search\n**Decision:** Hyphen separated\n**Why:** typed\n**Status:** Active\n")
        shown = self.log("show").stdout
        self.assertIn("Edited by hand", shown)
        self.assertIn("Hyphen separated", shown)
        self.assertIn("[search]", shown)
        self.log("add", "Next", "--why", "b", "--replaces", "D-007")
        shown = self.log("show").stdout
        self.assertIn("D-009", shown)  # numbering continues from the file
        self.assertNotIn("Edited by hand", shown)

    def test_damaged_entry_does_not_swallow_the_next(self):
        self.write_log("## D-001 · 2026-01-01\n**Decision:** Missing its why\n\n" + entry(2, "Intact one"))
        shown = self.log("show").stdout
        self.assertIn("Intact one", shown)
        self.assertNotIn("Missing its why", shown)
        self.log("add", "New", "--why", "c")
        self.assertIn("D-003", self.log("show").stdout)  # the damaged D-001 still counts for numbering

    def test_large_damaged_log_is_fast(self):
        self.write_log("".join(f"## D-{i} · 2026-01-01\n**Decision:** x\n\n" for i in range(1, 20001)))
        t = time.time()
        r = self.log("show", "--hook")
        self.assertEqual(r.returncode, 0)
        self.assertLess(time.time() - t, 10)

    def test_not_utf8_log(self):
        self.write_log("")
        self.logfile.write_bytes("## D-001 · 2026-01-01\n**Decision:** caf\xe9\n**Why:** x\n**Status:** active\n"
                                 .encode("cp1252"))
        r = self.log("show", "--hook")
        self.assertEqual(r.returncode, 0)
        self.assertIn("could not be read", r.stdout)
        r = self.log("add", "y", "--why", "z")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not UTF-8", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_home_log_never_used_and_no_project_refused(self):
        self.write_log(entry(1, "home secret"), self.home / ".claude" / "decisions.md")
        repo = self.home / "code" / "repo"
        (repo / ".git").mkdir(parents=True)
        out = self.log("show", "--hook", cwd=repo).stdout
        self.assertNotIn("home secret", out)
        notes = self.home / "notes"
        notes.mkdir()
        self.assertEqual(self.log("show", "--hook", cwd=notes).stdout, "")
        r = self.log("add", "x", "--why", "y", cwd=notes)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not inside a project", r.stderr)
        self.assertEqual(self.log("add", "x", "--why", "y", "--file", str(notes / "d.md"), cwd=notes).returncode, 0)

    def test_nested_repo_has_its_own_log(self):
        self.log("add", "Parent decision", "--why", "a")
        inner = self.proj / "vendor" / "sub"
        (inner / ".git").mkdir(parents=True)
        self.assertEqual(self.log("show", "--hook", cwd=inner).stdout, "")

    def test_replaces_edits_the_right_block(self):
        # indented Status line, and a damaged duplicate D-003 before the complete one
        self.write_log("## D-001 · 2026-01-01\n**Decision:** Indented\n**Why:** w\n  **Status:** active\n\n"
                       "## D-003 · 2026-01-01\n**Decision:** damaged copy\n\n" + entry(3, "Real three"))
        self.assertEqual(self.log("add", "A", "--why", "a", "--replaces", "d-1").returncode, 0)
        r = self.log("add", "B", "--why", "b", "--replaces", "D-3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("D-003 marked superseded", r.stdout)
        shown = self.log("show").stdout
        self.assertNotIn("Indented", shown)
        self.assertNotIn("Real three", shown)
        self.assertIn("superseded by D-004", self.logfile.read_text(encoding="utf-8"))
        self.assertNotEqual(self.log("add", "C", "--why", "c", "--replaces", "nope").returncode, 0)

    def test_retire(self):
        self.log("add", "Temporary rule", "--why", "a")
        self.log("add", "Lasting rule", "--why", "b")
        r = self.log("retire", "D-1", "--why", "no longer needed")
        self.assertEqual(r.returncode, 0, r.stderr)
        shown = self.log("show").stdout
        self.assertNotIn("Temporary rule", shown)
        self.assertIn("Lasting rule", shown)
        self.assertRegex(self.log("show", "--all").stdout, r"D-001 .*\(retired \d{4}-\d\d-\d\d: no longer needed\): Temporary rule")
        self.assertEqual(self.log("retire", "D-001", "--why", "again").returncode, 2)

    def test_add_says_when_it_creates_the_file(self):
        self.assertIn("(new file)", self.log("add", "One", "--why", "a").stdout)
        self.assertNotIn("(new file)", self.log("add", "Two", "--why", "b").stdout)

    def test_adds_while_others_read(self):
        self.log("add", "Seed", "--why", "s")
        script = str(SCRIPTS / "log.py")
        procs = [subprocess.Popen([sys.executable, script, "show", "--hook"], cwd=self.proj, env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(30)]
        adds = [subprocess.Popen([sys.executable, script, "add", f"Busy {i}", "--why", "p"], cwd=self.proj,
                                 env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for i in range(12)]
        results = [(p.wait(), p.communicate()[1]) for p in adds]
        for p in procs:
            p.communicate()
        self.assertEqual([c for c, _ in results], [0] * 12, results)
        shown = self.log("show").stdout
        self.assertEqual(sum(f"Busy {i} " in shown for i in range(12)), 12)
        self.assertEqual(list((self.proj / ".claude").glob("*.tmp")), [])

    def test_parallel_adds_lose_nothing(self):
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / "log.py"), "add", f"Parallel {i}", "--why", "p"],
                                  cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for i in range(8)]
        for p in procs:
            p.communicate()
        shown = self.log("show").stdout
        self.assertEqual(sum(f"Parallel {i}" in shown for i in range(8)), 8, shown)
        self.assertIn("D-008", shown)



def fact(n, text, source="notes.txt", status="active", date="2026-01-01"):
    return f"## F-{n:03d} · {date}\n**Fact:** {text}\n**Source:** {source}\n**Status:** {status}\n\n"


class FactTests(Base):
    def test_fact_recorded_with_its_own_numbering(self):
        self.log("add", "Decide one", "--why", "a")
        r = self.log("fact", "The CSV is unquoted", "--source", "data/x.csv", "--topic", "fuel")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("F-001", r.stdout)
        self.log("add", "Decide two", "--why", "b")
        text = self.logfile.read_text(encoding="utf-8")
        self.assertRegex(text, r"## F-001 · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d · fuel\n\*\*Fact:\*\* The CSV is unquoted\n"
                               r"\*\*Source:\*\* data/x.csv\n\*\*Status:\*\* active")
        self.assertIn("## D-002", text)
        shown = self.log("show").stdout
        self.assertIn("2 active decision(s), 1 active fact(s)", shown)
        self.assertIn("Source: data/x.csv", shown)

    def test_source_is_required_and_kinds_dont_mix(self):
        self.assertEqual(self.log("fact", "No source").returncode, 2)
        self.assertNotEqual(self.log("fact", "Blank", "--source", " ").returncode, 0)
        self.log("add", "D one", "--why", "a")
        self.log("fact", "F one", "--source", "s")
        r = self.log("fact", "F two", "--source", "s", "--replaces", "D-001")
        self.assertEqual(r.returncode, 2)
        self.assertIn("can only replace a fact", r.stderr)
        r = self.log("add", "D two", "--why", "b", "--replaces", "F-001")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("F two", self.logfile.read_text(encoding="utf-8"))

    def test_replace_and_retire_facts(self):
        self.log("fact", "Old count is 5", "--source", "s")
        self.log("fact", "Other", "--source", "s")
        r = self.log("fact", "Count is 6", "--source", "s", "--replaces", "F-1")
        self.assertIn("F-001 marked superseded", r.stdout)
        self.assertEqual(self.log("retire", "f-002", "--why", "moot").returncode, 0)
        shown = self.log("show").stdout
        self.assertIn("Count is 6", shown)
        self.assertNotIn("Old count", shown)
        self.assertNotIn("Other", shown)
        self.assertIn("superseded by F-003", self.log("show", "--all").stdout)

    def test_hook_shows_decisions_then_facts_with_own_intro(self):
        self.write_log(entry(1, "A rule") + fact(1, "A finding"))
        out = self.log("show", "--hook").stdout
        self.assertLess(out.index("A rule"), out.index("Facts found earlier"))
        self.assertLess(out.index("Facts found earlier"), out.index("A finding"))
        self.write_log(fact(1, "Only a finding"))
        out = self.log("show", "--hook").stdout
        self.assertNotIn("Decisions already made", out)
        self.assertIn("Only a finding", out)

    def test_hook_limit_gives_decisions_room_first(self):
        self.write_log("".join(entry(i, f"Decision {i} " + "x" * 60) for i in range(1, 61))
                       + "".join(fact(i, f"Fact {i} " + "y" * 60) for i in range(1, 401)))
        out = self.log("show", "--hook").stdout
        self.assertLess(len(out), 10000)
        for i in (1, 60):
            self.assertIn(f"Decision {i} ", out)  # all 60 decisions fit
        self.assertIn("Fact 400 ", out)            # newest facts kept
        self.assertNotIn("Fact 1 ", out)
        self.assertRegex(out, r"\(\d+ older fact\(s\) not shown")

    def test_hook_marks_facts_whose_source_file_changed(self):
        src = self.proj / "data" / "x.csv"
        src.parent.mkdir()
        src.write_text("a", encoding="utf-8")
        self.write_log(fact(1, "Stale one", source="data/x.csv:12", date="2020-01-01")
                       + fact(2, "Fresh one", source="data/x.csv", date="2999-01-01")
                       + fact(3, "A web page", source="https://example.com/x.csv", date="2020-01-01")
                       + fact(4, "Gone file", source="nothere/y.csv", date="2020-01-01"))
        out = self.log("show", "--hook").stdout
        line = {k: next(x for x in out.splitlines() if k in x) for k in ("Stale", "Fresh", "web page", "Gone")}
        self.assertIn("(source changed since)", line["Stale"])
        for k in ("Fresh", "web page", "Gone"):
            self.assertNotIn("(source changed since)", line[k])

    def test_same_day_edit_is_caught(self):
        src = self.proj / "notes.md"
        src.write_text("a", encoding="utf-8")
        old = time.time() - 120
        os.utime(src, (old, old))
        self.log("fact", "Notes say a", "--source", "notes.md:3:1")
        self.assertNotIn("(source changed since)", self.log("show", "--hook").stdout)
        src.write_text("b", encoding="utf-8")  # edited a moment later, same day
        later = time.time() + 5
        os.utime(src, (later, later))
        self.assertIn("(source changed since)", self.log("show", "--hook").stdout)

    def test_path_with_space_is_checked(self):
        src = self.proj / "My Notes.md"
        src.write_text("a", encoding="utf-8")
        self.write_log(fact(1, "Spaced", source="My Notes.md", date="2020-01-01"))
        self.assertIn("(source changed since)", self.log("show", "--hook").stdout)

    def test_outside_and_network_sources_are_not_checked_and_fast(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("a", encoding="utf-8")
        sources = [r"\\10.255.255.1\share\a.csv", "//10.255.255.1/share/a.csv", str(outside),
                   "../outside.txt", "Z:\\gone\\x.csv", "~/x.txt"]
        self.write_log("".join(fact(i, f"Far {i}", source=src, date="2020-01-01")
                               for i, src in enumerate(sources * 5, 1)))
        t = time.time()
        out = self.log("show", "--hook").stdout
        self.assertLess(time.time() - t, 5)
        self.assertNotIn("(source changed since)", out)

    def test_lowercase_ids_are_read(self):
        self.write_log("## f-007 · 2026-01-01\n**Fact:** hand typed\n**Source:** s\n**Status:** active\n\n"
                       "## d-003 · 2026-01-01\n**Decision:** typed too\n**Why:** w\n**Status:** active\n")
        shown = self.log("show").stdout
        self.assertIn("F-007", shown)
        self.assertIn("D-003", shown)
        self.assertIn("F-008", self.log("fact", "next", "--source", "s").stdout)

    def test_retire_fact_leaves_same_numbered_decision(self):
        self.log("add", "Decision one", "--why", "w")
        self.log("fact", "Fact one", "--source", "s")
        self.log("retire", "F-001", "--why", "moot")
        shown = self.log("show").stdout
        self.assertIn("Decision one", shown)
        self.assertNotIn("Fact one", shown)

    def test_decisions_filling_the_budget_leave_a_note_for_facts(self):
        self.write_log("".join(entry(i, f"Decision {i} " + "x" * 200) for i in range(1, 201))
                       + fact(1, "A finding"))
        out = self.log("show", "--hook").stdout
        self.assertLessEqual(len(out), 9000 + 200)  # newlines may become CRLF on Windows
        self.assertIn("Decision 200 ", out)
        self.assertNotIn("A finding", out)
        self.assertIn("not shown", out.splitlines()[-1])

    def test_old_log_without_facts_still_works(self):
        self.write_log("# Decisions\n\n" + entry(4, "Legacy"))
        self.log("fact", "New finding", "--source", "s")
        self.log("add", "Next", "--why", "w")
        text = self.logfile.read_text(encoding="utf-8")
        self.assertIn("## F-001", text)
        self.assertIn("## D-005", text)


class InstallTests(Base):
    def settings(self, path=None):
        return json.loads((path or self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))

    def test_install_keeps_other_settings_and_is_idempotent(self):
        sp = self.home / ".claude" / "settings.json"
        original = json.dumps({"model": "x", "hooks": {
            "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo other"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]}})
        sp.write_text(original, encoding="utf-8")
        for _ in range(3):
            r = self.run_script("install_hook.py")
            self.assertEqual(r.returncode, 0, r.stderr)
        s = self.settings()
        self.assertEqual(s["model"], "x")
        self.assertEqual(s["hooks"]["Stop"][0]["hooks"][0]["command"], "echo stop")
        cmds = [h["command"] for g in s["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertIn("echo other", cmds)
        self.assertEqual(sum("log.py" in c for c in cmds), 1)
        self.assertEqual(s["hooks"]["SessionStart"][-1]["matcher"], "compact")
        self.assertEqual((self.home / ".claude" / "settings.json.bak").read_text(encoding="utf-8"), original)

    def test_lookalike_hook_is_not_touched(self):
        sp = self.home / ".claude" / "settings.json"
        mine = "python /x/decision-logger/changelog.py"
        sp.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": mine}]}]}}),
                      encoding="utf-8")
        self.run_script("install_hook.py")
        self.run_script("install_hook.py", "--remove")
        self.assertEqual(self.settings()["hooks"]["SessionStart"][0]["hooks"][0]["command"], mine)

    def test_on_and_remove(self):
        self.run_script("install_hook.py", "--on", "compact,resume")
        self.assertEqual(self.settings()["hooks"]["SessionStart"][-1]["matcher"], "compact|resume")
        self.run_script("install_hook.py", "--remove")
        self.assertNotIn("hooks", self.settings())

    def test_bad_input_and_odd_shapes_refused_without_writing(self):
        r = self.run_script("install_hook.py", "--dry-run")
        self.assertIn("would write", r.stdout)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        self.assertEqual(self.run_script("install_hook.py", "--on", "later").returncode, 2)
        sp = self.home / ".claude" / "settings.json"
        for bad in ("{not json", '{"hooks": []}', '{"hooks": {"SessionStart": {}}}', "[1, 2]"):
            sp.write_text(bad, encoding="utf-8")
            r = self.run_script("install_hook.py")
            self.assertEqual(r.returncode, 2, bad)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(sp.read_text(encoding="utf-8"), bad)

    def test_odd_entries_inside_session_start_are_kept(self):
        sp = self.home / ".claude" / "settings.json"
        odd = ["just a string", {"matcher": "startup"}, {"hooks": ["also a string"]}]
        sp.write_text(json.dumps({"hooks": {"SessionStart": odd}}), encoding="utf-8")
        self.assertEqual(self.run_script("install_hook.py").returncode, 0)
        self.assertEqual(self.settings()["hooks"]["SessionStart"][:3], odd)

    def test_project_install_goes_to_root_settings_local(self):
        r = self.run_script("install_hook.py", "--project", cwd=self.proj / "sub" / "deep")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("log.py", json.dumps(self.settings(self.proj / ".claude" / "settings.local.json")))
        self.assertFalse((self.proj / ".claude" / "settings.json").exists())
        self.assertFalse((self.proj / "sub" / "deep" / ".claude").exists())

    def _run_installed(self, shell_args):
        self.log("add", "Hook end to end", "--why", "it must really load")
        self.run_script("install_hook.py")
        cmd = self.settings()["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
        return subprocess.run([*shell_args, cmd], cwd=self.proj,
                              env={**self.env, "CLAUDE_PROJECT_DIR": str(self.proj)},
                              capture_output=True, text=True, encoding="utf-8")

    def test_installed_command_runs_in_bash(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("no bash")
        r = self._run_installed([bash, "-c"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Hook end to end", r.stdout)

    def test_installed_command_runs_in_powershell(self):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("no PowerShell")
        r = self._run_installed([ps, "-NoProfile", "-Command"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Hook end to end", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
