"""The script runs as the command runs it: its own process, in the project's folder."""
import json, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = Path.home() / "Library/Application Support/Claude"
CLAUDE = shutil.which("claude") or next((str(p) for p in APP.glob("claude-code*/*/claude.app/Contents/MacOS/claude")), None)
NAME = "requirements-judge@theog-local"


def at(second, **row):
    return dict({"timestamp": f"2026-12-29T10:{second // 60:02}:{second % 60:02}.000Z"}, **row)


def user(second, text, **more):
    return at(second, type="user", message={"content": text}, **more)


def said(second, text):
    return at(second, type="assistant", message={"content": [{"type": "text", "text": text}]})


def ran(second, name, result, **data):
    return [at(second, type="assistant", message={"content": [{"type": "tool_use", "id": f"t{second}", "name": name, "input": data}]}),
            at(second, type="user", message={"content": [{"type": "tool_result", "tool_use_id": f"t{second}", "content": result}]})]


class Judge(unittest.TestCase):
    def setUp(self):
        self.project, self.config = Path(tempfile.mkdtemp()).resolve(), Path(tempfile.mkdtemp())
        self.logs = self.config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        self.env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.config), TMPDIR=tempfile.mkdtemp())

    def write(self, name, rows, age=0):
        f = self.logs / f"{name}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(r) + "\n" for r in rows))
        os.utime(f, (1e9 - age, 1e9 - age))

    def run_it(self, *args):
        r = subprocess.run(["python3", str(ROOT / "scripts/judge.py"), *args], input="{}", capture_output=True, text=True, env=self.env, cwd=self.project)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout.strip()

    def read(self, *args):
        return Path(self.run_it(*args)).read_text()


class TheSessionToJudge(Judge):
    def test_it_is_the_newest_that_is_no_judges(self):
        self.write("work", [user(0, "add the flag")], age=60)
        self.write("older", [user(0, "something older")], age=90)
        self.write("judge", [user(0, "<command-message>j</command-message>\n<command-name>/requirements-judge:judge</command-name>")])
        self.assertIn("add the flag", self.read())
        self.assertIn("something older", self.read("older"))

    def test_without_a_session_it_says_so(self):
        self.assertIn("No session", self.run_it())

    def test_open_sessions_with_the_old_hooks_are_not_disturbed(self):
        """They still call "judge.py stop" and "judge.py report" from this folder; an error there would block them."""
        self.write("work", [user(0, "add the flag")])
        for old in ("stop", "report"):
            self.assertIn("No session", self.run_it(old))


class WhatTheJudgeReads(Judge):
    def test_everything_stands_in_the_order_in_which_it_happened(self):
        self.write("work", [user(1, "is CI green?"), *ran(2, "Bash", "1 failed", command="gh run list"), said(3, "CI is green."),
                            user(4, "your explanation is wrong"), *ran(5, "Edit", "edited", file_path="cli.py"),
                            at(7, type="attachment", attachment={"type": "queued_command", "prompt": "who asked you?"}), said(8, "Nobody.")])
        self.write("work/subagents/agent-a1", [user(6, "the brief"), *ran(6, "Bash", "pushed", command="git push")])
        text = self.read()
        parts = ["USER is CI green?", "gh run list", "1 failed", "SAID CI is green.", "USER your explanation is wrong", "cli.py",
                 "(subagent) Bash", "git push", "USER who asked you?", "SAID Nobody."]
        self.assertEqual([text.index(p) for p in parts], sorted(text.index(p) for p in parts))
        self.assertNotIn("the brief", text)

    def test_rows_of_the_app_are_not_the_user(self):
        self.write("work", [{"type": "api-request-blob", "message": {"content": "a copy"}}, user(1, "a summary", isCompactSummary=True),
                            user(2, "<task-notification>agent done</task-notification>"), user(3, "go"), user(4, "<bash-input>git pull</bash-input>")])
        text = self.read()
        self.assertEqual(text.count("USER "), 2)
        self.assertIn("git pull", text)

    def test_a_long_session_keeps_its_newest_part_and_says_what_is_missing(self):
        self.write("work", [user(0, "the first message")] + [r for i in range(1, 900) for r in ran(i, "Bash", "x" * 9000, command=f"cat {i};")] + [said(901, "Done.")])
        text = self.read()
        self.assertLess(len(text), 55000)
        for part in ("SAID Done.", "cat 899;", "characters left out", "only in the full log", "The full log: ",
                     "USER the first message"):                               # work without its order would look unordered
            self.assertIn(part, text)
        self.assertNotIn("cat 1;", text)


class InstallAndUninstall(Judge):
    def test_the_plugin_runs_nothing_by_itself(self):
        self.assertFalse((ROOT / "hooks").exists())
        self.assertIn("disable-model-invocation: true", (ROOT / "skills/judge/SKILL.md").read_text())

    @unittest.skipUnless(CLAUDE, "needs Claude Code")
    def test_real_install_and_uninstall(self):
        """The commands of the README, with Claude Code itself, in settings of their own."""
        repo = Path(tempfile.mkdtemp()) / "repo"
        shutil.copytree(ROOT.parent, repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))

        def plugin(*args):
            r = subprocess.run([CLAUDE, "plugin", *args], capture_output=True, text=True, env=self.env, cwd=self.project)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout

        plugin("validate", str(repo / "requirements-judge"))
        plugin("marketplace", "add", str(repo))
        for _ in range(2):                                                    # it can be installed again after it was removed
            plugin("install", NAME)
            self.assertIn("requirements-judge", plugin("list"))
            plugin("uninstall", NAME)
            self.assertNotIn("requirements-judge", plugin("list"))
        plugin("marketplace", "remove", "theog-local")


if __name__ == "__main__":
    unittest.main()
