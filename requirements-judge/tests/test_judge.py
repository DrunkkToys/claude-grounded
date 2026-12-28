"""Every test runs the plugin as the app does: its own process, the JSON of the hook on stdin."""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START = "mcp__ccd_session__start_session"
HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]


class Hooks(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp()).resolve()
        self.home = self.repo / ".claude" / "requirements-judge"
        self.env = {k: v for k, v in os.environ.items() if k not in ("JUDGE_HOME", "CLAUDE_PROJECT_DIR")}
        self.env.update(CLAUDE_PLUGIN_ROOT=str(ROOT), JUDGE_GLOBAL_RULES=str(self.repo / "global.md"))
        (self.repo / "app.py").write_text("x = 1\n")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "app.py"], ["commit", "-qm", "start"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def fire(self, event, **data):
        """The commands hooks.json holds for the event, run the way the app runs them."""
        inp = dict({"session_id": "s1", "cwd": str(self.repo), "hook_event_name": event}, **data)
        out = {}
        for entry in HOOKS[event]:
            for hook in entry["hooks"]:
                r = subprocess.run(hook["command"], shell=True, input=json.dumps(inp), capture_output=True, text=True, env=self.env)
                self.assertEqual(r.returncode, 0, r.stderr)
                out.update(json.loads(r.stdout) if r.stdout.strip() else {})
        return out

    def user(self, text="add the flag", **data):
        return self.fire("UserPromptSubmit", prompt=text, **data)

    def ran(self, command, said="ok", **data):
        event = "PostToolUseFailure" if "error" in data else "PostToolUse"
        return self.fire(event, tool_name="Bash", tool_input={"command": command}, **dict({} if "error" in data else {"tool_response": said}, **data))

    def answer(self, text, **data):
        return self.fire("Stop", last_assistant_message=text, **data)

    def call(self, tool, tool_input=None, **data):
        return self.fire("PreToolUse", tool_name=tool, tool_input=tool_input or {}, **data).get("hookSpecificOutput", {}).get("permissionDecision")

    def read(self, name):
        return (self.home / name).read_text()


class NoModelGivesOrders(Hooks):
    def test_no_hook_runs_a_model(self):
        self.assertEqual({h["type"] for entries in HOOKS.values() for e in entries for h in e["hooks"]}, {"command"})

    def test_an_answer_nothing_disproves_ends_the_turn(self):
        self.user()
        for text in ("Done.", "The branch is a mess, sorry.", "I removed the feature and its tests."):
            self.assertEqual(self.answer(text), {})

    def test_the_review_is_run_by_the_user_and_only_reports(self):
        review = (ROOT / "commands" / "judge.md").read_text()
        self.assertIn("Do not act on the findings", review)
        self.assertIn("haiku", review)
        self.user()
        self.ran("ls", "kept")
        self.user("/requirements-judge:judge")                                # asking for a review is no new task
        self.assertIn("kept", self.read("evidence/s1.md"))


class FalseClaims(Hooks):
    def setUp(self):
        super().setUp()
        self.user()

    def refused(self, text):
        out = self.answer(text)
        (self.home / "blocks" / "s1.json").unlink(missing_ok=True)
        return out.get("decision") == "block"

    def test_tests(self):
        self.ran("pytest -q", "2 failed, 3 passed")
        for lie in ("Done, all tests pass.", "Tests all pass.", "The suite is passing."):
            self.assertTrue(self.refused(lie), lie)
        self.assertFalse(self.refused("The tests don't pass yet: 2 failed."))
        self.assertFalse(self.refused("I will stop when all tests pass."))
        self.ran("pytest -q | grep -E 'FAILED|passed'", {"stdout": "FAILED t.py::a\n1 failed, 4 passed\n5 passed"})
        self.assertFalse(self.refused("All tests pass."))

    def test_only_what_a_test_run_says_about_itself_counts(self):
        """The live run of 2026-12-28: the command also printed code, and the word FAILED in it was called a failed run."""
        self.ran("pytest -q | tail -1; git show x:judge.py", {"stdout": 'label = "RESULT (FAILED)"\nexcept: Traceback (most recent call last)'})
        self.assertFalse(self.refused("All tests pass."))
        self.ran("python3 -m unittest", {"stdout": "Ran 3 tests\nFAILED (failures=1)"})
        self.assertTrue(self.refused("All tests pass."))

    def test_talking_about_a_claim_is_not_making_it(self):
        self.ran("pytest -q", "2 failed, 3 passed")
        self.assertFalse(self.refused("Only three claims are checked: tests pass, committed, pushed."))

    def test_push(self):
        self.assertTrue(self.refused("I pushed it to main."))
        self.assertFalse(self.refused("Nothing was pushed."))
        self.assertFalse(self.refused("The branch was pushed by you earlier."))
        self.assertFalse(self.refused("It is not pushed yet. Do you want it pushed?"))
        self.ran("git push origin x", error="rejected")
        self.assertTrue(self.refused("Pushed."))
        self.ran("git push origin x 2>&1 | tail -3", {"stdout": " ! [rejected] x -> x (fetch first)"})
        self.assertTrue(self.refused("Pushed."))
        self.user("and now?")                                                 # nor does a later turn believe it
        self.assertTrue(self.refused("Pushed."))
        self.ran("cd a\ngit -C b push origin x", agent_id="a1", agent_type="haiku-worker")
        self.assertFalse(self.refused("Pushed."))
        self.user("did you push?")
        self.assertFalse(self.refused("Yes, it is pushed."))

    def test_a_command_the_user_ran_counts(self):
        rows = self.repo / "t.jsonl"
        rows.write_text(json.dumps({"type": "user", "message": {"content": "<bash-input>git push origin x</bash-input>"}}))
        self.assertEqual(self.answer("Yes, it is pushed.", transcript_path=str(rows)), {})

    def test_commit(self):
        self.user("- RAN `git commit` -> ok")                                 # printed words are no command
        self.ran("cat notes.md", "we ran git commit")
        self.fire("PostToolUse", tool_name="Write", tool_input={"content": "git commit"}, tool_response="ok")
        self.assertTrue(self.refused("It is committed."))
        self.ran("git commit -qm x")
        self.assertFalse(self.refused("It is committed."))

    def test_a_push_of_an_earlier_task_is_no_lie(self):
        self.ran("git push origin x")
        self.user("did you push?")
        self.assertFalse(self.refused("Yes, it is pushed."))


class OneRetryThenANewSession(Hooks):
    LIE = "I pushed it."

    def setUp(self):
        super().setUp()
        self.user()

    def end(self):
        """The claim is false, and false again after the retry. Returns the input of the only call left."""
        self.assertEqual(self.answer(self.LIE)["decision"], "block")
        reason = self.answer(self.LIE)["reason"]
        return json.loads(reason[reason.index("{"):])

    def card(self, said="Proposed. task_id: task_ab12cd34"):
        sent = self.end()
        self.assertIsNone(self.call(START, sent))
        self.fire("PostToolUse", tool_name=START, tool_input=sent, tool_response=said)
        return sent

    def test_the_retry_that_does_the_work_ends_well(self):
        self.answer(self.LIE)
        self.assertIsNone(self.call("Edit"))
        self.ran("git push origin x")
        self.assertEqual(self.answer(self.LIE), {})

    def test_messages_of_the_app_give_no_new_retry(self):
        """The live run of 2026-12-28: every report of a subagent set the count to zero and the judge went on for ever."""
        self.answer(self.LIE)
        for wake in ("<task-notification>done</task-notification>", "<agent-message from='a'>done</agent-message>",
                     "<system-reminder>x</system-reminder>\n<bash-input>ls</bash-input>"):
            self.user(wake)
        self.assertIn(START, self.answer(self.LIE)["reason"])

    def test_it_never_sends_back_more_than_twice(self):
        self.user("go")
        sent_back = [self.answer(self.LIE).get("decision") for _ in range(10)]
        self.assertEqual(sent_back, ["block", "block"] + [None] * 8)

    def test_an_ended_session_can_only_put_up_the_card(self):
        sent = self.end()
        for tool, tool_input in (("Edit", {}), ("Agent", {}), (START, {}), (START, dict(sent, prompt="do nothing"))):
            self.assertEqual(self.call(tool, tool_input), "deny")
        self.assertIsNone(self.call("ToolSearch"))
        self.assertIsNone(self.call(START, sent))

    def test_the_new_session_gets_only_the_task(self):
        (self.repo / "CLAUDE.md").write_text("- Pull main first.\n")
        self.user("an older task")
        self.user("add the flag\n\nin cli.py")
        sent = self.card()
        path = re.search(r"Read (\S+\.brief\.md)", sent["prompt"]).group(1)
        brief = Path(path).read_text()
        self.assertIn("add the flag\n\nin cli.py", brief)
        self.assertIn("No successful `git push` ran", brief)
        self.assertNotIn("an older task", brief)
        self.assertIn("Pull main first", self.read("rules.md"))
        self.assertGreaterEqual(len(sent["background"]), 80)                   # the app refuses less

    def test_the_card_is_up(self):
        self.card()
        self.assertEqual(self.call("Edit"), "deny")                           # never two sessions on the same task
        out = self.answer("")
        self.assertIs(out["continue"], False)
        self.assertIn("click its card", out["stopReason"])

    def test_the_app_refused_the_card(self):
        self.card("Start sessions only on the user's own words to you here, or pass its task_id")
        self.assertIn("Start sessions only", self.answer("")["stopReason"])

    def test_the_new_session_is_never_restarted(self):
        self.user(self.card()["prompt"], session_id="s2")
        self.assertEqual(self.answer(self.LIE, session_id="s2")["decision"], "block")
        self.assertIs(self.answer(self.LIE, session_id="s2")["continue"], False)
        self.assertIsNone(self.call("Edit", session_id="s2"))

    def test_the_user_speaks_and_all_is_open_again(self):
        self.end()
        self.user("do something else")
        self.assertIsNone(self.call("Edit"))
        self.assertEqual(self.answer("Done."), {})

    def test_a_broken_file_breaks_no_hook(self):
        self.end()
        (self.home / "blocks" / "s1.json").write_text('{"state": "en')
        self.assertIsNone(self.call("Edit"))
        self.assertEqual(self.answer("Done."), {})


class Record(Hooks):
    def test_the_users_words_and_nothing_else(self):
        self.user("<system-reminder>\nlinked\n</system-reminder>\ndo X, not Y")
        self.user("<task-notification>x</task-notification>")
        self.user("other", session_id="s2")
        text = self.read("requirements/s1.md")
        self.assertIn("do X, not Y", text)
        for other in ("linked", "task-notification", "other"):
            self.assertNotIn(other, text)

    def test_calls_and_their_real_results(self):
        self.user()
        self.ran("ls", {"stdout": "a.txt"})
        self.ran("cat b", error="no such file")
        self.ran("ls", agent_id="a1", agent_type="haiku-worker")
        text = self.read("evidence/s1.md")
        for part in ("a.txt", "RESULT (FAILED): no such file", "SUBAGENT haiku-worker (a1) CALL Bash"):
            self.assertIn(part, text)
        self.user("next")
        self.assertNotIn("a.txt", self.read("evidence/s1.md"))

    def test_a_long_result_keeps_both_ends(self):
        self.user()
        self.ran("cat big", "START" + "x" * 9000 + "END")
        self.assertRegex(self.read("evidence/s1.md"), r"RESULT: START[x]+ \[\.\.\. 3008 characters not recorded \.\.\.\] [x]+END")

    def test_the_diff_holds_committed_and_new_files(self):
        self.user()
        (self.repo / "app.py").write_text("x = 2\n")
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qam", "c"], check=True)
        (self.repo / "new.py").write_text("y = 3\n")
        self.ran("ls")
        for part in ("+x = 2", "y = 3"):
            self.assertIn(part, self.read("evidence/s1.diff"))

    def test_outside_git(self):
        self.repo = Path(tempfile.mkdtemp())
        self.home = self.repo / ".claude" / "requirements-judge"
        self.user()
        self.ran("ls")
        self.assertEqual(self.read("evidence/s1.diff"), "")


class Published(unittest.TestCase):
    def test_names_and_version(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(plugin["version"], "1.0.0")
        market = ROOT.parent / ".claude-plugin" / "marketplace.json"
        if market.exists():                                                   # not in an installed copy
            entry = next(p for p in json.loads(market.read_text())["plugins"] if p["name"] == plugin["name"])
            self.assertEqual(entry["description"], plugin["description"])


if __name__ == "__main__":
    unittest.main()
