import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "scripts"))
import judge  # noqa: E402

CLAUDE = shutil.which("claude") or os.environ.get("CLAUDE_CODE_EXECPATH")


def user(text, at, **more):
    return {"type": "user", "timestamp": at, "message": {"content": text}, **more}


def said(text, at):
    return {"type": "assistant", "timestamp": at, "message": {"content": [{"type": "text", "text": text}]}}


def ran(name, args, result, at, failed=False):
    return [
        {"type": "assistant", "timestamp": at, "message": {"content": [
            {"type": "tool_use", "id": at, "name": name, "input": args}]}},
        {"type": "user", "timestamp": at, "message": {"content": [
            {"type": "tool_result", "tool_use_id": at, "content": result, "is_error": failed}]}}]


class Timeline(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.log = self.folder / "s1.jsonl"

    def text(self, *rows):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return judge.timeline(self.log)

    def test_messages_answers_and_calls_stand_in_the_order_they_happened(self):
        text = self.text(user("add a login", "1"), *ran("Edit", {"file_path": "a.py"}, "ok", "2"), said("done", "3"),
                         user("is it tested?", "4"), *ran("Bash", {"command": "pytest"}, "1 failed", "5", failed=True))
        places = [text.index(t) for t in ("USER add a login", "DID Edit", "SAID done", judge.THIS_TURN,
                                          "USER is it tested?", "RESULT (FAILED): 1 failed")]
        self.assertEqual(places, sorted(places))

    def test_a_command_the_user_ran_starts_no_new_turn(self):
        text = self.text(user("fix it", "1"), *ran("Edit", {}, "ok", "2"), user("<bash-input>git pull</bash-input>", "3"))
        self.assertLess(text.index(judge.THIS_TURN), text.index("DID Edit"))

    def test_words_of_the_app_are_not_the_users(self):
        text = self.text(user("fix it", "1"), user("<task-notification>x</task-notification>", "2"),
                         user("a summary", "3", isCompactSummary=True), user("a skill", "4", isMeta=True))
        self.assertEqual(text.count("USER"), 1)

    def test_a_message_sent_while_claude_worked_counts(self):
        text = self.text(user("fix it", "1"), {"type": "attachment", "timestamp": "2", "attachment": {
            "type": "queued_command", "prompt": "stop, leave the tests alone"}})
        self.assertIn("USER stop, leave the tests alone", text)

    def test_what_a_subagent_did_is_there(self):
        agents = self.folder / "s1" / "subagents"
        agents.mkdir(parents=True)
        (agents / "a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ran("Bash", {"command": "git push"}, "ok", "2")))
        self.assertIn("DID (subagent) Bash", self.text(user("fix it", "1")))

    def test_a_long_session_keeps_every_order_and_the_whole_turn(self):
        old = [r for i in range(300) for r in ran("Bash", {"command": f"old {i}"}, "x" * 500, f"1{i:04}")]
        text = self.text(user("never touch the tests", "0"), *old, user("fix it", "2"), *ran("Edit", {}, "last", "3"))
        self.assertIn("USER never touch the tests", text)
        self.assertIn("RESULT: last", text)
        self.assertNotIn("old 0", text)
        self.assertLess(len(text), judge.SIZE + 10000)

    def test_a_turn_longer_than_the_space_still_shows_every_step(self):
        steps = [r for i in range(300) for r in ran("Bash", {"command": f"step {i}."}, "x" * 500, f"1{i:04}")]
        text = self.text(user("fix it", "0"), *steps)
        self.assertLess(text.index(judge.THIS_TURN), text.index("step 0."))
        self.assertEqual(text.count("DID Bash"), 300)


class OpenSessions(unittest.TestCase):
    def test_a_session_still_on_the_old_version_is_not_blocked(self):
        """Exit code 2 of its hook would refuse every command there."""
        for event in ("stop", "report"):
            done = subprocess.run([sys.executable, str(PLUGIN / "scripts/judge.py"), event], input="{}",
                                  capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (0, ""))


@unittest.skipUnless(CLAUDE, "Claude Code is not on this machine")
class Install(unittest.TestCase):
    def test_a_real_install_and_uninstall(self):
        config = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, config, ignore_errors=True)

        def claude(*args):
            done = subprocess.run([CLAUDE, "plugin", *args], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "CLAUDE_CONFIG_DIR": config})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout

        claude("marketplace", "add", str(PLUGIN.parent))
        claude("install", "requirements-judge@theog-local")
        self.assertIn("requirements-judge@theog-local", claude("list"))
        claude("uninstall", "requirements-judge@theog-local")
        self.assertNotIn("requirements-judge@theog-local", claude("list"))


if __name__ == "__main__":
    unittest.main()
