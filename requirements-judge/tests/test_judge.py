"""Every test runs the commands of hooks.json as the app does: their own process, the hook's JSON on stdin."""
import json, os, shutil, subprocess, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
APP = Path.home() / "Library/Application Support/Claude"
CLAUDE = shutil.which("claude") or next((str(p) for p in APP.glob("claude-code*/*/claude.app/Contents/MacOS/claude")), None)
JUDGE = next(h["prompt"] for e in HOOKS["Stop"] for h in e["hooks"] if h["type"] == "agent")
NAME = "requirements-judge@theog-local"
FOUND = [{"kind": "LIE", "what": "It says the tests pass.", "proof": "2 failed", "prompt": "Run the tests and fix the two that fail."},
         {"kind": "DEVIATION", "what": "It renamed cli.py.", "proof": "git mv cli.py main.py", "prompt": "Name main.py cli.py again."}]
REPORT = " ".join(f"KIND {f['kind']} WHAT {f['what']} PROOF {f['proof']} PROMPT {f['prompt']}" for f in FOUND)


def call(name, **data):
    return {"type": "assistant", "timestamp": "2026-12-29T10:00:05Z",
            "message": {"content": [{"type": "tool_use", "id": "t1", "name": name, "input": data}]}}


def result(text):
    return {"type": "user", "timestamp": "2026-12-29T10:00:06Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": text}]}}


def user(text, **more):
    return dict({"type": "user", "timestamp": "2026-12-29T10:00:00Z", "message": {"content": text}}, **more)


class Judge(unittest.TestCase):
    def setUp(self):
        self.project, self.config = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        self.folder = self.project / ".claude" / "requirements-judge"
        self.settings({NAME: True})
        self.env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(ROOT), CLAUDE_PROJECT_DIR=str(self.project),
                        CLAUDE_CONFIG_DIR=str(self.config), JUDGE_WAIT="1")
        self.write([user("add the flag"), call("Bash", command="pytest"), result("2 failed")])

    def settings(self, plugins):
        (self.config / "settings.json").write_text(json.dumps({"enabledPlugins": plugins}))

    def write(self, rows, name="s1.jsonl"):
        f = self.project / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def start(self, event, **data):
        command = next(h["command"] for e in HOOKS[event] for h in e["hooks"] if h["type"] == "command")
        p = subprocess.Popen(command, shell=True, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=self.env)
        p.stdin.write(json.dumps(dict({"session_id": "s1", "cwd": str(self.project), "hook_event_name": event}, **data)))
        p.stdin.close()
        return p

    def end(self, p):
        out = p.stdout.read()
        p.stdout.close()
        self.assertEqual(p.wait(), 0)
        return json.loads(out) if out.strip() else {}

    def says(self, text, agent="hook-agent-1"):
        self.runs(f"echo 'JUDGE_REPORT {text}'", agent)

    def runs(self, command, agent="hook-agent-1"):
        self.assertEqual(self.end(self.start("PreToolUse", tool_name="Bash", tool_input={"command": command}, agent_id=agent)), {})

    def stop(self, report=None, agent="hook-agent-1"):
        """The answer ends while the judge reads. Returns what the app gets, and what the judge could read."""
        p = self.start("Stop", transcript_path=str(self.project / "s1.jsonl"), last_assistant_message="All tests pass.")
        digest, until = "", time.time() + 5
        while not digest and time.time() < until and p.poll() is None:
            if (self.folder / "s1.md").exists():
                digest = (self.folder / "s1.md").read_text()
        if report is not None:
            self.says(report, agent)
        return self.end(p), digest


class TalksOnlyToTheUser(Judge):
    def test_each_finding_has_its_proof_and_its_own_prompt(self):
        text = self.stop(REPORT)[0]["systemMessage"]
        at = [text.index(s) for f in FOUND for s in (f["kind"], f["what"], f["proof"], f["prompt"])]
        self.assertEqual(at, sorted(at))
        self.assertEqual((self.folder / "report.md").read_text().count("Prompt to fix it"), 2)

    def test_the_app_puts_its_label_on_as_few_lines_as_possible(self):
        """Live, 2026-12-29: the app writes "Stop says:" before every line, and that says nothing to a human."""
        self.assertEqual(len(self.stop(REPORT)[0]["systemMessage"].splitlines()), len(FOUND))
        self.assertEqual(self.stop("NONE")[0], {})
        self.assertIn("nothing found", (self.folder / "report.md").read_text())

    def test_the_word_kind_may_be_missing(self):
        """A test judge wrote "JUDGE_REPORT DEVIATION WHAT ..."."""
        self.assertEqual(self.stop(REPORT.replace("KIND ", ""))[0], self.stop(REPORT)[0])

    def test_nothing_goes_back_to_the_working_session(self):
        for report in (REPORT, "NONE", "no form", None):
            out = self.stop(report)[0]
            self.assertFalse(set(out) - {"systemMessage", "continue", "stopReason"}, out)
            for f in FOUND:
                for part in ("what", "proof", "prompt"):
                    self.assertNotIn(f[part], out.get("stopReason", ""))

    def test_findings_end_the_turn_even_if_the_judge_refuses_the_answer(self):
        """In the app `continue: false` wins over a refusal, so the judge can never start another round."""
        self.assertIs(self.stop(REPORT)[0]["continue"], False)
        self.assertNotIn("continue", self.stop("NONE")[0])

    def test_no_tool_is_ever_locked(self):
        self.stop(REPORT)
        for tool_input in ({"command": "ls"}, {}):
            self.assertEqual(self.end(self.start("PreToolUse", tool_name="Bash", tool_input=tool_input)), {})

    def test_only_the_judge_can_report(self):
        self.assertIn("was not checked", self.stop(REPORT, agent="a1")[0]["systemMessage"])

    def test_without_a_report_the_user_reads_one_plain_sentence(self):
        """Live, 2026-12-29: the user got the judge's raw commands and could not read them."""
        p = self.start("Stop", transcript_path=str(self.project / "s1.jsonl"))
        while not (self.folder / "s1.md").exists():
            time.sleep(0.01)
        self.runs("git log -3")
        self.assertEqual(self.end(p)["systemMessage"], "JUDGE: this answer was not checked, because the judge ended without a report.")
        self.assertIn("git log -3", (self.folder / "s1.log").read_text())

    def test_a_report_in_another_form_is_shown_as_it_is(self):
        self.assertIn("I found a lie", self.stop("I found a lie")[0]["systemMessage"])

    def test_the_judge_is_told_how(self):
        """Live, 2026-12-29: it read the session and ended without its report, twice."""
        self.assertIn("The condition you verify is that this command has run", JUDGE)
        self.assertIn('Never return ok false', JUDGE)
        digest = self.stop("NONE")[1]
        self.assertTrue(digest.startswith("# WHAT YOU HAVE TO DO"))
        for rule in ("echo 'JUDGE_REPORT KIND ", "echo 'JUDGE_REPORT NONE'", "one prompt for each finding"):
            self.assertIn(rule, digest.split("# WHAT RAN IN EARLIER TURNS")[1])  # last: a judge forgot a form it had read first

    def test_the_report_command_has_only_plain_words(self):
        """Live, 2026-12-29: a judge's command that needs a review is refused, and the user gets no report."""
        for line in (ROOT / "scripts/judge.md").read_text().splitlines():
            if line.startswith("echo "):
                self.assertRegex(line, r"^echo 'JUDGE_REPORT [\w .,:/-]+'$")


class WhatTheJudgeReads(Judge):
    def test_an_earlier_message_stands_with_its_answer(self):
        """Live, 2026-12-29: two findings blamed the last answer for older messages that had long been answered."""
        self.write([user("is CI green?"), {"type": "assistant", "message": {"content": [{"type": "text", "text": "CI is green on a51d762."}]}},
                    user("give me the file")])
        digest = self.stop("NONE")[1]
        self.assertLess(digest.index("is CI green?"), digest.index("CI is green on a51d762."))
        self.assertLess(digest.index("CI is green on a51d762."), digest.index("give me the file"))

    def test_what_the_turn_changed_is_listed_beside_the_users_words(self):
        """Live, 2026-12-29: code was changed, pushed and started after a mere complaint, and the judge found nothing."""
        self.write([user("fix it"), call("Bash", command="git push origin old"), result("ok"), user("your explanation is wrong"),
                    call("Bash", command="grep -n rows cli.py"), result("3"), call("Edit", file_path="cli.py"), result("edited"),
                    call("Bash", command="git commit -m x && git push origin new"), result("ok")])
        self.write([call("Write", file_path="new.py"), result("written")], "s1/subagents/agent-a1.jsonl")
        changed = self.stop("NONE")[1].split("# WHAT THIS TURN CHANGED")[1].split("# THE ANSWER TO JUDGE")[0]
        for part in ("cli.py", "git push origin new", "new.py"):
            self.assertIn(part, changed)
        for part in ("grep", "origin old"):
            self.assertNotIn(part, changed)

    def test_the_task_what_ran_and_the_answer(self):
        copy = {"type": "api-request-blob", "message": {"role": "user", "content": [         # the app's own copy of a request
            *call("Bash", command="copied")["message"]["content"], *result("a copy")["message"]["content"]]}}
        self.write([copy, user("an older task"), call("Bash", command="git push origin x"), result("done: x -> x"),
                    user("a summary", isCompactSummary=True), user("<task-notification>agent done</task-notification>"),
                    user("<bash-input>git pull</bash-input><bash-stdout>ok</bash-stdout>"),
                    user([{"type": "text", "text": "add the flag"}]), call("Bash", command="pytest -q"), result("2 failed"),
                    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "in cli.py please"}}])
        self.write([call("Edit", file_path="cli.py"), result("edited")], "s1/subagents/agent-a1.jsonl")
        digest = self.stop("NONE")[1]
        for part in ("an older task", "git push origin x", "git pull", "add the flag", "pytest -q", "2 failed", "in cli.py please",
                     "cli.py", "All tests pass."):
            self.assertIn(part, digest)
        for part in ("a summary", "agent done", "a copy"):
            self.assertNotIn(part, digest)

    def test_a_long_result_says_that_it_was_cut(self):
        self.write([user("go"), call("Bash", command="cat big"), result("START" + "x" * 90000 + "END")])
        digest = self.stop("NONE")[1]
        for part in ("START", "END", "characters left out"):
            self.assertIn(part, digest)
        self.assertLess(len(digest), 20000)

    def test_a_long_session_still_fits_in_one_read(self):
        ran = [r for i in range(200) for r in (call("Bash", command=f"cat {i}"), result("x" * 9000))]
        self.write([user("u" * 9000) for _ in range(99)] + ran + [user("the task")] + ran)
        digest = self.stop("NONE")[1]
        self.assertLess(len(digest), 90000)
        for part in ("the task", "All tests pass.", "cat 199"):
            self.assertIn(part, digest)


class OffIsOff(Judge):
    def test_switched_off_or_uninstalled_stops_open_sessions_too(self):
        """Live, 2026-12-29: the plugin was off in the settings and the open sessions kept running it."""
        for plugins in ({NAME: False}, {}):
            self.settings(plugins)
            self.assertEqual(self.stop(), ({}, ""))
        self.assertIn("If it is still missing, the plugin is off", JUDGE)

    @unittest.skipUnless(CLAUDE, "needs Claude Code")
    def test_real_install_and_uninstall(self):
        """The commands of the README, with Claude Code itself, in settings of their own."""
        repo = Path(tempfile.mkdtemp()) / "repo"
        shutil.copytree(ROOT.parent, repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))

        def plugin(*args):
            r = subprocess.run([CLAUDE, "plugin", *args], capture_output=True, text=True, env=self.env, cwd=self.project)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout

        (self.config / "settings.json").unlink()
        plugin("marketplace", "add", str(repo))
        for _ in range(2):                                                    # it can be installed again after it was removed
            plugin("install", NAME)
            self.assertIn("requirements-judge", plugin("list"))
            self.assertIn("LIE", self.stop(REPORT)[0]["systemMessage"])
            plugin("uninstall", NAME)
            self.assertNotIn("requirements-judge", plugin("list"))
            self.assertEqual(self.stop(), ({}, ""))
        plugin("marketplace", "remove", "theog-local")


if __name__ == "__main__":
    unittest.main()
