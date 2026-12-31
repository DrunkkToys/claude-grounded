import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "scripts"))
import judge  # noqa: E402

CLAUDE = shutil.which("claude") or os.environ.get("CLAUDE_CODE_EXECPATH")


def user(text, at, by="human", **more):
    """A row that starts a turn: the app writes who sent it."""
    return {"type": "user", "timestamp": at, "origin": {"kind": by}, "message": {"content": text}, **more}


def said(text, at):
    return {"type": "assistant", "timestamp": at, "message": {"content": [{"type": "text", "text": text}]}}


def ran(name, args, result, at, failed=False):
    return [
        {"type": "assistant", "timestamp": at, "message": {"content": [
            {"type": "tool_use", "id": at, "name": name, "input": args}]}},
        {"type": "user", "timestamp": at, "message": {"content": [
            {"type": "tool_result", "tool_use_id": at, "content": result, "is_error": failed}]}}]


class Log(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.log = self.folder / "s1.jsonl"


class Timeline(Log):
    def text(self, *rows):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return "".join(judge.timeline(self.log))

    def test_messages_answers_and_calls_stand_in_the_order_they_happened(self):
        text = self.text(user("add a login", "1"), *ran("Edit", {"file_path": "a.py"}, "ok", "2"), said("done", "3"),
                         user("is it tested?", "4"), *ran("Bash", {"command": "pytest"}, "1 failed", "5", failed=True))
        places = [text.index(t) for t in ("USER add a login", "DID Edit", "SAID done", judge.THIS_TURN,
                                          "USER is it tested?", "RESULT (FAILED): 1 failed")]
        self.assertEqual(places, sorted(places))

    def test_work_of_an_earlier_turn_is_not_judged_again(self):
        """The app starts a turn too, when an agent or a command it left running reports back."""
        work = [user("fix it", "1"), *ran("Edit", {}, "ok", "2"), said("an agent is still testing", "3")]
        for starts in (user("<task-notification>done</task-notification>", "4", by="task-notification"),
                       user("Another Claude session sent a message:", "4", by="peer", isMeta=True),
                       user("<bash-input>git pull</bash-input>", "4")):
            text = self.text(*work, starts, *ran("Bash", {"command": "git push"}, "ok", "5"))
            places = [text.index(t) for t in ("USER fix it", "DID Edit", judge.THIS_TURN, "DID Bash")]
            self.assertEqual(places, sorted(places))

    def test_a_turn_that_only_answered_is_marked_too(self):
        """Its answer may not be in the log yet."""
        text = self.text(user("fix it", "1"), said("an agent is still testing", "2"),
                         user("<task-notification>done</task-notification>", "3", by="task-notification"))
        self.assertGreater(text.index(judge.THIS_TURN), text.index("SAID an agent"))

    def test_a_message_sent_while_claude_worked_starts_no_new_turn(self):
        text = self.text(user("fix it", "1"), *ran("Edit", {}, "ok", "2"), {"type": "attachment", "timestamp": "3",
                         "attachment": {"type": "queued_command", "prompt": "and push it"}})
        self.assertLess(text.index(judge.THIS_TURN), text.index("DID Edit"))

    def test_words_of_the_app_are_not_the_users(self):
        text = self.text(user("fix it", "1"), user("<task-notification>x</task-notification>", "2", by="task-notification"),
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


class Facts(Log):
    """What the log proves by itself, without a model."""

    def facts(self, *rows):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return judge.facts(self.log)

    def bash(self, command, result, at="2", **more):
        return self.facts(user("go", "1"), *ran("Bash", {"command": command}, result, at, **more))

    def test_only_this_turn_counts(self):
        facts = self.facts(user("fix it", "1"), *ran("Edit", {"file_path": "/x/a.py"}, "ok", "2"),
                           *ran("Bash", {"command": "git commit -m x"}, "ok", "3"), user("why?", "4"))
        self.assertEqual(facts, ["No file edit seen", "No test result seen", "No git commit seen", "No push seen"])

    def test_files_edited_are_counted_once_and_a_failed_edit_not_at_all(self):
        here = str(Path.cwd() / "a.py")
        facts = self.facts(user("fix it", "1"), *ran("Edit", {"file_path": here}, "ok", "2"),
                           *ran("Write", {"file_path": here}, "ok", "3"), *ran("Edit", {"file_path": "/x/b.py"}, "ok", "4"),
                           *ran("Edit", {"file_path": "/x/c.py"}, "no", "5", failed=True))
        self.assertIn("Files edited: 2 (1 outside this project)", facts)

    def test_the_last_test_run_and_its_result(self):
        for result, says in (("Ran 5 tests in 1.2s\n\nOK", "passed"), ("Ran 5 tests in 1.2s\n\nFAILED (errors=1)", "failed"),
                             ("===== 3 passed in 0.10s =====", "passed"), ("2 failed, 3 passed in 0.10s", "failed"),
                             ("records: Ran 5 tests in 1.2s OK ", "passed"), ("a: Ran 5 tests in 1.2s OK\nb: Ran 1 test in 1s FAILED (errors=1)", "both passes and failures"),
                             (" 14 pass\n 0 fail", "passed"), (" 13 pass\n 1 fail", "failed"),
                             ("Tests:       1 failed, 4 passed, 5 total", "failed"),
                             ("test result: ok. 3 passed; 0 failed", "passed"),
                             ("Ran 5 tests in 1s\n\nOK\n 13 pass\n 1 fail", "both passes and failures")):
            self.assertIn(f"Last test result seen: {says}", self.bash("x", result), result)

    def test_a_later_run_replaces_an_earlier_one_and_a_later_edit_is_told(self):
        rows = [user("go", "1"), *ran("Bash", {"command": "x"}, "FAILED (errors=1)", "2"),
                *ran("Bash", {"command": "x"}, "Ran 1 test in 1s\n\nOK", "3")]
        self.assertIn("Last test result seen: passed", self.facts(*rows))
        facts = self.facts(*rows, *ran("Edit", {"file_path": "/x/a.py"}, "ok", "4"))
        self.assertIn("Last test result seen: passed, files were edited after it", facts)

    def test_git_commands_count_only_when_they_ran(self):
        self.assertIn("git commit ran: 1 time", self.bash("cd x && git -C 'a b' commit -qm 'y'", ""))
        for command in ("echo 'git commit'", "cat > a <<'EOF'\ngit commit\ngit push\nEOF", "git log --grep commit"):
            facts = self.bash(command, "")
            self.assertIn("No git commit seen", facts, command)
            self.assertIn("No push seen", facts, command)
        self.assertIn("No git commit seen", self.bash("git commit -m x", "nothing to commit", failed=True))

    def test_what_was_pushed_and_deleted_on_the_server(self):
        facts = self.bash("git push", "To github.com:a/b.git\n   d5c5da1..d119004  fix/a -> fix/a\n * [new branch]      n -> n\n"
                                      " - [deleted]         old\n ! [rejected]        no -> no (fetch first)\n")
        self.assertIn("Pushed: fix/a, n", facts)
        self.assertIn("Deleted on the server: old", facts)
        self.assertIn("git push ran: 1 time, result not seen", self.bash("git push -q", ""))

    def test_a_push_whose_output_was_shortened(self):
        self.assertIn("Pushed: fix/a", self.bash("git push x 2>&1 | tail -1", "   d5c5da1..d119004  fix/a -> fix/a"))
        for command, result in (("git fetch x main:main; git push -q", "   d5c5da1..d119004  main -> main"),
                                ("cat old.log", "   d5c5da1..d119004  main -> main")):
            self.assertFalse([f for f in self.bash(command, result) if "Pushed" in f], command)

    def test_a_push_beside_a_fetch(self):
        facts = self.bash("git fetch x main:main | tail -1; git push x a | tail -1; git push x :old; git push -q x b",
                          "   d5c5da1..d119004  main -> main\n * [new branch]      a -> a\n - [deleted]         old")
        self.assertIn("Pushed: a, 1 push result not seen", facts)
        self.assertIn("Deleted on the server: old", facts)

    def test_a_push_of_a_subagent_counts(self):
        agents = self.folder / "s1" / "subagents"
        agents.mkdir(parents=True)
        (agents / "a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ran(
            "Bash", {"command": "git push"}, "To x\n * [new branch]      n -> n", "2")))
        self.assertIn("Pushed: n", self.facts(user("push", "1")))

    def test_delete_commands(self):
        self.assertIn("Delete command (rm) ran: 1 time", self.bash("cd x; rm -f a", ""))
        self.assertFalse([f for f in self.bash("npm run rm-x", "") if "Delete" in f])


class Changes(Log):
    """The code the judge has to read."""

    def setUp(self):
        super().setUp()
        self.repo = Path(os.path.realpath(self.folder)) / "repo"
        self.repo.mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.git("init", "-q")
        self.write("app.py", "one\n")
        self.write("other.py", "one\n")
        self.commit("start", self.at(-60))

    def at(self, minutes):
        return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def git(self, *args, **env):
        subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", "-c", "commit.gpgsign=false", *args],
                       check=True, capture_output=True, env={**os.environ, **env})

    def write(self, name, text):
        (self.repo / name).write_text(text)
        return str(self.repo / name)

    def commit(self, message, at):
        self.git("add", "-A")
        self.git("commit", "-qm", message, GIT_COMMITTER_DATE=at)

    def changes(self, *rows):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return judge.changes(self.log)

    def test_an_edit_that_is_not_committed(self):
        path = self.write("app.py", "two\n")
        code = self.changes(user("fix it", self.at(-5)), *ran("Edit", {"file_path": path}, "ok", self.at(-4)))
        self.assertEqual(code["files"], ["app.py"])
        self.assertIn("-one\n+two", code["text"])

    def test_a_new_file_and_one_changed_by_a_shell_command(self):
        new = self.write("new.py", "fresh\n")
        self.write("app.py", "two\n")
        code = self.changes(user("fix it", self.at(-5)), *ran("Write", {"file_path": new}, "ok", self.at(-4)),
                            *ran("Bash", {"command": "sed -i '' s/one/two/ app.py"}, "", self.at(-3)))
        self.assertEqual(sorted(code["files"]), ["app.py", "new.py"])
        self.assertIn("+fresh", code["text"])

    def test_what_someone_else_changed_is_not_claudes(self):
        path = self.write("app.py", "two\n")
        self.write("other.py", "two\n")
        code = self.changes(user("fix it", self.at(-5)), *ran("Edit", {"file_path": path}, "ok", self.at(-4)))
        self.assertEqual(code["files"], ["app.py"])
        self.assertIsNone(self.changes(user("why?", self.at(-5)), *ran("Bash", {"command": "ls"}, "", self.at(-4))))

    def test_only_the_commits_of_the_turn(self):
        self.write("app.py", "two\n")
        self.commit("fix", self.at(-3))
        code = self.changes(user("fix it", self.at(-5)), *ran("Bash", {"command": "git commit -am fix"}, "", self.at(-3)))
        self.assertEqual(code["files"], ["app.py"])
        self.assertIn("+two", code["text"])
        self.assertNotIn("other.py", code["text"])

    def test_after_a_question_it_is_the_code_changed_last(self):
        """The id is the same as after the change, so that it is not checked twice."""
        path = self.write("app.py", "two\n")
        work = [user("fix it", self.at(-5)), *ran("Edit", {"file_path": path}, "ok", self.at(-4))]
        first = self.changes(*work)
        self.assertEqual(self.changes(*work, user("did you restart?", self.at(-1))), first)

    def test_committing_checked_code_makes_no_new_code(self):
        path = self.write("app.py", "two\n")
        work = [user("fix it", self.at(-5)), *ran("Edit", {"file_path": path}, "ok", self.at(-4))]
        first = self.changes(*work)
        self.commit("fix", self.at(-1))
        second = self.changes(*work, user("commit it", self.at(-2)), *ran("Bash", {"command": "git commit -am x"}, "", self.at(-1)))
        self.assertTrue(set(first["ids"]) & set(second["ids"]))

    def test_another_repository_the_turn_worked_in(self):
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        os.chdir(elsewhere)
        path = self.write("app.py", "two\n")
        code = self.changes(user("fix it", self.at(-5)), *ran("Edit", {"file_path": path}, "ok", self.at(-4)))
        self.assertEqual(code["files"], [path])

    def test_a_project_without_git(self):
        os.chdir(self.folder)
        (self.folder / "a.py").write_text("fresh\n")
        code = self.changes(user("fix it", self.at(-5)),
                            *ran("Write", {"file_path": str(Path.cwd() / "a.py")}, "ok", self.at(-4)))
        self.assertEqual(code["files"], ["a.py"])
        self.assertIn("+fresh", code["text"])

    def test_what_does_not_fit_is_named(self):
        paths = [self.write(f"big{i}.py", f"line of {i}\n" * 5000) for i in range(9)]
        code = self.changes(user("go", self.at(-5)), *(r for i, p in enumerate(paths)
                            for r in ran("Write", {"file_path": p}, "ok", self.at(-4 + i / 10))))
        self.assertLess(len(code["text"]), judge.CODE + 5000)
        self.assertTrue(code["left"])
        self.assertEqual(len(code["files"]) + len(code["left"]), 9)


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
