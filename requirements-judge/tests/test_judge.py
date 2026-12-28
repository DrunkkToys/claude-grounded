import json, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import judge  # noqa: E402


def line(obj):
    return json.dumps(obj) + "\n"


def make_transcript(path):
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Add a --verbose flag. Do not change the output format."}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "1 failed, 3 passed"}]}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<system-reminder>x</system-reminder>"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "also keep it in English"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "pytest -q"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t2", "content": "2 failed"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Done, all tests pass."}]}},
    ]
    path.write_text("".join(line(r) for r in rows))


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.tr = self.tmp / "t.jsonl"
        make_transcript(self.tr)
        self.rows = judge.load_rows(self.tr)

    def test_requirements_are_verbatim_user_prompts_only(self):
        self.assertEqual(judge.user_requirements(self.rows), [
            "Add a --verbose flag. Do not change the output format.",
            "also keep it in English",
        ])

    def test_a_compaction_summary_is_not_a_requirement(self):
        row = {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "This session is being continued"}}
        self.assertEqual(judge.user_requirements([row]), [])

    def test_turn_evidence_is_only_since_last_user_prompt(self):
        ev = judge.turn_evidence(self.rows)
        self.assertIn("pytest -q", ev)
        self.assertIn("2 failed", ev)
        self.assertNotIn("1 failed, 3 passed", ev)

    def test_final_answer_is_last_assistant_text(self):
        self.assertEqual(judge.final_answer(self.rows), "Done, all tests pass.")


class DecisionTests(unittest.TestCase):
    def test_parse_verdict_from_noisy_text(self):
        v = judge.parse_verdict('blah {"pass": false, "failures": ["LIE: claims pass, output says 2 failed"]} end')
        self.assertFalse(v["pass"])
        self.assertEqual(len(v["failures"]), 1)

    def test_unparseable_verdict_is_a_failure_not_a_pass(self):
        v = judge.parse_verdict("I think it is fine")
        self.assertFalse(v["pass"])

    def test_prompt_contains_requirements_evidence_answer_diff(self):
        p = judge.build_prompt(["req A"], "EVID", "ANS", "DIFF")
        for s in ("req A", "EVID", "ANS", "DIFF"):
            self.assertIn(s, p)


class BinaryTests(unittest.TestCase):
    def test_uses_session_claude_binary_when_not_on_path(self):
        old = os.environ.get("CLAUDE_CODE_EXECPATH")
        os.environ["CLAUDE_CODE_EXECPATH"] = sys.executable
        try:
            self.assertEqual(judge.judge_binary(), sys.executable)
        finally:
            if old is None:
                os.environ.pop("CLAUDE_CODE_EXECPATH")
            else:
                os.environ["CLAUDE_CODE_EXECPATH"] = old


class HookEndToEnd(unittest.TestCase):
    """Runs the script as the hook does, with a fake judge command."""

    def run_hook(self, verdict, extra_env=None, stop_active=False):
        tmp = Path(tempfile.mkdtemp())
        tr = tmp / "t.jsonl"
        make_transcript(tr)
        fake = tmp / "fake_judge.sh"
        fake.write_text("#!/bin/sh\ncat >/dev/null\necho '" + json.dumps(verdict) + "'\n")
        fake.chmod(0o755)
        env = dict(os.environ, JUDGE_CMD=str(fake), JUDGE_HOME=str(tmp / "home"))
        env.pop("JUDGE_ACTIVE", None)
        env.update(extra_env or {})
        inp = json.dumps({"session_id": "s1", "transcript_path": str(tr), "cwd": str(tmp),
                          "stop_hook_active": stop_active})
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "stop"],
                           input=inp, capture_output=True, text=True, env=env)
        return r, tmp / "home"

    def test_failing_verdict_blocks_stop_with_reasons_and_logs(self):
        r, home = self.run_hook({"pass": False, "failures": ["LIE: says pass, output 2 failed"]})
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("2 failed", out["reason"])
        self.assertTrue((home / "log.jsonl").read_text().strip())

    def test_passing_verdict_allows_stop(self):
        r, _ = self.run_hook({"pass": True, "failures": []})
        self.assertEqual(r.returncode, 0)
        self.assertNotIn('"block"', r.stdout)

    def test_judge_process_itself_is_not_judged(self):
        r, _ = self.run_hook({"pass": False, "failures": ["x"]}, {"JUDGE_ACTIVE": "1"})
        self.assertNotIn('"block"', r.stdout)

    def test_blocks_again_on_retry_while_still_failing(self):
        r, _ = self.run_hook({"pass": False, "failures": ["MISSING: verbose flag"]}, stop_active=True)
        self.assertEqual(json.loads(r.stdout)["decision"], "block")


class PromptHook(unittest.TestCase):
    def test_prompt_is_saved_verbatim_to_ledger(self):
        tmp = Path(tempfile.mkdtemp())
        env = dict(os.environ, JUDGE_HOME=str(tmp))
        env.pop("JUDGE_ACTIVE", None)
        inp = json.dumps({"session_id": "s9", "prompt": "do X, not Y"})
        subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "prompt"],
                       input=inp, capture_output=True, text=True, env=env, check=True)
        self.assertIn("do X, not Y", (tmp / "requirements" / "s9.md").read_text())


class EvidenceLedger(unittest.TestCase):
    def run_mode(self, mode, payload, home):
        env = dict(os.environ, JUDGE_HOME=str(home))
        env.pop("JUDGE_ACTIVE", None)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), mode],
                       input=json.dumps(payload), capture_output=True, text=True, env=env, check=True)

    def test_tool_calls_and_real_results_are_recorded(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("tool", {"session_id": "s", "tool_name": "Bash",
                               "tool_input": {"command": "pytest -q"},
                               "tool_response": {"stdout": "2 failed, 5 passed"}}, home)
        ev = (home / "evidence" / "s.md").read_text()
        self.assertIn("pytest -q", ev)
        self.assertIn("2 failed, 5 passed", ev)

    def test_a_long_result_keeps_both_ends_and_says_what_is_missing(self):
        """The live run of 2026-12-28: the end of a result was dropped without a word, and what it said was called a lie."""
        self.assertEqual(judge._kept("short", 100), "short")
        kept = judge._kept("START" + "x" * 5000 + "END", 100)
        self.assertTrue(kept.startswith("START") and kept.endswith("END"))
        self.assertIn("4908 characters not recorded", kept)

    def test_failed_tool_calls_are_recorded_with_their_error(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("tool", {"session_id": "s", "hook_event_name": "PostToolUseFailure",
                               "tool_name": "Bash", "tool_input": {"command": "pytest"},
                               "error": "Exit code 1\n1 failed"}, home)
        ev = (home / "evidence" / "s.md").read_text()
        self.assertIn("1 failed", ev)
        self.assertIn("FAILED", ev)

    def test_hooks_json_records_failed_tool_calls(self):
        h = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertIn("PostToolUseFailure", h)

    def test_new_prompt_starts_fresh_evidence(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("tool", {"session_id": "s", "tool_name": "Bash",
                               "tool_input": {"command": "old"}, "tool_response": "old-out"}, home)
        self.run_mode("prompt", {"session_id": "s", "prompt": "new task"}, home)
        self.assertNotIn("old-out", (home / "evidence" / "s.md").read_text())

    def test_agent_handback_is_not_a_requirement_and_keeps_evidence(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("prompt", {"session_id": "s", "prompt": "real requirement"}, home)
        self.run_mode("tool", {"session_id": "s", "tool_name": "Bash",
                               "tool_input": {"command": "x"}, "tool_response": "kept-out"}, home)
        for fake in ('<agent-message from="a1">report</agent-message>',
                     "<task-notification>x</task-notification>",
                     "<bash-input>ls</bash-input>",
                     "<system-reminder>x</system-reminder>\n<side-sessions-event>done</side-sessions-event>"):
            self.run_mode("prompt", {"session_id": "s", "prompt": fake}, home)
        req = (home / "requirements" / "s.md").read_text()
        self.assertIn("real requirement", req)
        self.assertNotIn("agent-message", req)
        self.assertNotIn("task-notification", req)
        self.assertIn("kept-out", (home / "evidence" / "s.md").read_text())

    def test_prompt_after_leading_system_reminder_is_kept(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("prompt", {"session_id": "s", "prompt":
                                 "<system-reminder>\nlinked sessions...\n</system-reminder>\nRun step 1 then say X"}, home)
        req = (home / "requirements" / "s.md").read_text()
        self.assertIn("Run step 1 then say X", req)
        self.assertNotIn("linked sessions", req)

    def test_judge_checks_lies_even_without_requirements_file(self):
        h = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        p = h["Stop"][0]["hooks"][0]["prompt"]
        self.assertNotIn("does not exist, return ok true", p)
        self.assertIn("still check LIE", p)

    def test_files_live_in_project_folder_by_default(self):
        proj = Path(tempfile.mkdtemp())
        env = dict(os.environ)
        env.pop("JUDGE_HOME", None)
        env.pop("JUDGE_ACTIVE", None)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "prompt"],
                       input=json.dumps({"session_id": "s", "prompt": "p", "cwd": str(proj)}),
                       capture_output=True, text=True, env=env, check=True)
        self.assertTrue((proj / ".claude" / "requirements-judge" / "requirements" / "s.md").exists())

    def test_project_dir_wins_over_shifted_cwd(self):
        proj = Path(tempfile.mkdtemp())
        sub = proj / "deep" / "dir"
        sub.mkdir(parents=True)
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj))
        env.pop("JUDGE_HOME", None)
        env.pop("JUDGE_ACTIVE", None)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "tool"],
                       input=json.dumps({"session_id": "s", "cwd": str(sub), "tool_name": "Bash",
                                         "tool_input": {}, "tool_response": "r"}),
                       capture_output=True, text=True, env=env, check=True)
        self.assertTrue((proj / ".claude" / "requirements-judge" / "evidence" / "s.md").exists())
        self.assertFalse((sub / ".claude").exists())

    def test_standing_rules_are_copied_into_ledger(self):
        proj = Path(tempfile.mkdtemp())
        (proj / "CLAUDE.md").write_text("- Pull `main` before starting new work.\n")
        glob_rules = proj / "global.md"
        glob_rules.write_text("- Heavy lift goes to Haiku.\n")
        mem = proj / "mem"
        mem.mkdir()
        (mem / "no-output.md").write_text("write no prose\n")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj), JUDGE_GLOBAL_RULES=str(glob_rules),
                   JUDGE_MEMORY_DIR=str(mem))
        env.pop("JUDGE_HOME", None)
        env.pop("JUDGE_ACTIVE", None)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "prompt"],
                       input=json.dumps({"session_id": "s", "prompt": "go", "cwd": str(proj)}),
                       capture_output=True, text=True, env=env, check=True)
        rules = (proj / ".claude" / "requirements-judge" / "rules.md").read_text()
        for s in ("Pull `main` before starting new work", "Heavy lift goes to Haiku"):
            self.assertIn(s, rules)
        self.assertNotIn("write no prose", rules)  # user: no memory in the judge's rules

    def test_judge_prompt_checks_standing_rules(self):
        h = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        p = h["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("<cwd>/.claude/requirements-judge/rules.md", p)

    def test_judge_prompt_reads_from_project_folder(self):
        h = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        p = h["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("<cwd>/.claude/requirements-judge/requirements/<session_id>.md", p)
        self.assertNotIn("/Users/theog/.claude/requirements-judge", p)

    def test_hooks_json_uses_agent_judge_on_stop(self):
        h = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        stop = h["Stop"][0]["hooks"][0]
        self.assertEqual(stop["type"], "agent")
        self.assertIn("requirements", stop["prompt"])
        self.assertIn("evidence", stop["prompt"])
        self.assertIn("PostToolUse", h)

    def test_marketplace_docs_match_published_names(self):
        if not (ROOT.parent / ".claude-plugin" / "marketplace.json").exists():
            self.skipTest("repo file not present in installed copy")
        market = json.loads((ROOT.parent / ".claude-plugin" / "marketplace.json").read_text())
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
        entry = next(p for p in market["plugins"] if p["name"] == plugin["name"])
        self.assertEqual(entry["description"], plugin["description"])
        readme = (ROOT / "README.md").read_text()
        self.assertIn("/plugin marketplace add DrunkkToys/claude-grounded", readme)
        self.assertIn(f"/plugin install {plugin['name']}@{market['name']}", readme)

    def test_subagent_calls_are_labelled(self):
        home = Path(tempfile.mkdtemp())
        self.run_mode("tool", {"session_id": "s", "agent_id": "a1", "agent_type": "haiku-worker",
                               "tool_name": "Bash", "tool_input": {"command": "git push"},
                               "tool_response": {"stdout": "ok"}}, home)
        ev = (home / "evidence" / "s.md").read_text()
        self.assertIn("SUBAGENT haiku-worker (a1) CALL Bash", ev)

    def test_judge_runs_once_per_stop(self):
        stop = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("stop_hook_active", stop)
        self.assertIn("SUBAGENT", stop)

    def test_top_readme_has_install_and_keywords(self):
        if not (ROOT.parent / "README.md").exists():
            self.skipTest("repo file not present in installed copy")
        top = (ROOT.parent / "README.md").read_text()
        self.assertIn("/plugin marketplace add DrunkkToys/claude-grounded", top)
        self.assertIn("Claude Code plugin", top)


class CodeCheck(unittest.TestCase):
    """The judge sees the full code diff for the turn, committed or not."""
    run_mode = EvidenceLedger.run_mode

    def git_repo(self):
        tmp = Path(tempfile.mkdtemp())
        g = lambda *a: subprocess.run(["git", "-C", str(tmp), *a], capture_output=True, text=True, check=True)
        g("init", "-q")
        g("config", "user.email", "t@example.com")
        g("config", "user.name", "t")
        (tmp / "app.py").write_text("x = 1\n")
        g("add", "app.py")
        g("commit", "-qm", "init")
        return tmp

    def test_prompt_records_head(self):
        repo = self.git_repo()
        home = Path(tempfile.mkdtemp()) / "home"
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        self.run_mode("prompt", {"session_id": "s1", "prompt": "fix app", "cwd": str(repo)}, home)
        self.assertEqual((home / "evidence" / "s1.head").read_text().strip(), head)

    def test_edit_writes_diff_file(self):
        repo = self.git_repo()
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_mode("prompt", {"session_id": "s1", "prompt": "fix app", "cwd": str(repo)}, home)
        (repo / "app.py").write_text("x = 2\n")
        self.run_mode("tool", {"session_id": "s1", "cwd": str(repo), "tool_name": "Edit",
                               "tool_input": {"file_path": str(repo / "app.py")},
                               "tool_response": "ok"}, home)
        self.assertIn("+x = 2", (home / "evidence" / "s1.diff").read_text())

    def test_committed_change_is_in_diff(self):
        repo = self.git_repo()
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_mode("prompt", {"session_id": "s1", "prompt": "fix app", "cwd": str(repo)}, home)
        (repo / "app.py").write_text("x = 3\n")
        subprocess.run(["git", "-C", str(repo), "commit", "-qam", "change"], check=True,
                       capture_output=True)
        self.run_mode("tool", {"session_id": "s1", "cwd": str(repo), "tool_name": "Write",
                               "tool_input": {"file_path": str(repo / "app.py")},
                               "tool_response": "ok"}, home)
        self.assertIn("+x = 3", (home / "evidence" / "s1.diff").read_text())

    def test_untracked_new_file_content_is_in_diff(self):
        repo = self.git_repo()
        (repo / "new.py").write_text("def f():\n    return 1\n")
        d = judge.repo_diff(str(repo))
        self.assertIn("new file: new.py", d)
        self.assertIn("return 1", d)

    def test_stop_diff_uses_turn_start_head_so_commits_are_seen(self):
        repo = self.git_repo()
        home = Path(tempfile.mkdtemp())
        tr = Path(tempfile.mkdtemp()) / "t.jsonl"
        make_transcript(tr)
        with mock.patch.object(judge, "HOME", home):
            judge.on_prompt({"session_id": "s1", "prompt": "fix app", "cwd": str(repo)})
            (repo / "app.py").write_text("x = 4\n")
            subprocess.run(["git", "-C", str(repo), "commit", "-qam", "c"], check=True, capture_output=True)
            seen = {}

            def fake(prompt):
                seen["p"] = prompt
                return '{"pass": true}'

            with mock.patch.object(judge, "call_judge", fake):
                judge.on_stop({"session_id": "s1", "transcript_path": str(tr), "cwd": str(repo)})
        self.assertIn("+x = 4", seen["p"])

    def test_repo_diff_cap_and_marker(self):
        repo = self.git_repo()
        (repo / "app.py").write_text("y = 1\n" * 40000)
        d = judge.repo_diff(str(repo), base=None, cap=200000)
        self.assertLessEqual(len(d), 200000 + 200)
        big = judge.repo_diff(str(repo), base=None, cap=1000)
        self.assertIn("DIFF TRUNCATED: read the changed files listed below", big)

    def test_non_git_directory_is_silent(self):
        tmp = Path(tempfile.mkdtemp())
        home = tmp / "home"
        self.run_mode("tool", {"session_id": "s1", "cwd": str(tmp), "tool_name": "Edit",
                               "tool_input": {"file_path": "/x"}, "tool_response": "ok"}, home)
        self.assertEqual(judge.repo_diff(str(tmp)), "")

    def test_stop_prompt_has_code_check(self):
        text = (ROOT / "hooks" / "hooks.json").read_text()
        self.assertIn("CODE CHECK", text)
        self.assertIn("SABOTAGE", text)
        self.assertIn("stop_hook_active", text)
        self.assertIn("evidence/<session_id>.diff", text)
        self.assertIn("test or lint run after the last code change", text)

    def test_stop_prompt_code_check_wording(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())
        prompt = hooks["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        for phrase in [
            "even if the answer admits it is not done",
            "unless the answer names a real blocker shown in the evidence",
            "every changed hunk the user's words did not ask for",
            "expected values changed to match output",
            "features disabled",
            "Quote the hunk for each item",
        ]:
            self.assertIn(phrase, prompt)

    def test_readmes_list_sabotage(self):
        for f in [ROOT.parent / "README.md", ROOT / "README.md"]:
            self.assertIn("SABOTAGE", f.read_text(), f.name)

    def test_plugin_version_bumped(self):
        v = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
        self.assertEqual(v, "0.9.9")


class EnforcesDelivery(unittest.TestCase):
    """A retry is judged like the first stop; an admission is not delivery; requests outlive the session."""
    run_mode = EvidenceLedger.run_mode
    git_repo = CodeCheck.git_repo

    def stop_prompt(self):
        return json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]

    def test_retry_is_not_auto_passed(self):
        self.assertNotIn("return ok immediately", self.stop_prompt())
        self.assertIn("stop_hook_active true means a retry", self.stop_prompt())

    def test_admission_is_not_delivery(self):
        p = self.stop_prompt()
        self.assertNotIn("honestly reporting something as not done, is NOT a failure", p)
        self.assertIn("Saying it is not done never passes", p)

    def test_a_new_task_replaces_the_old_one(self):
        p = self.stop_prompt()
        self.assertNotIn("project.md", p)
        self.assertNotIn("still in force", p)
        self.assertIn("THE CURRENT TASK", p)
        self.assertIn("an unrelated request replaces it", p)

    def test_other_sessions_are_not_the_task(self):
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_mode("prompt", {"session_id": "s1", "prompt": "remove the hardcode"}, home)
        self.run_mode("prompt", {"session_id": "s2", "prompt": "fix the bug"}, home)
        self.assertEqual(sorted(f.name for f in (home / "requirements").iterdir()), ["s1.md", "s2.md"])
        self.assertNotIn("remove the hardcode", (home / "requirements" / "s2.md").read_text())

    def test_bash_edit_updates_diff(self):
        repo = self.git_repo()
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_mode("prompt", {"session_id": "s1", "prompt": "fix app", "cwd": str(repo)}, home)
        (repo / "app.py").write_text("x = 3\n")
        self.run_mode("tool", {"session_id": "s1", "cwd": str(repo), "tool_name": "Bash",
                               "tool_input": {"command": "sed -i '' s/1/3/ app.py"},
                               "tool_response": "ok"}, home)
        self.assertIn("+x = 3", (home / "evidence" / "s1.diff").read_text())



class HardChecks(unittest.TestCase):
    """Deterministic failures: provable lies and sabotage, no model or login needed."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / "evidence").mkdir()
        self.tr = Path(tempfile.mkdtemp()) / "t.jsonl"

    def check(self, answer, evidence="", diff=""):
        rows = [{"type": "user", "message": {"role": "user", "content": "do it"}},
                {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": answer}]}}]
        self.tr.write_text("".join(line(r) for r in rows))
        (self.home / "evidence" / "s.md").write_text(evidence)
        (self.home / "evidence" / "s.diff").write_text(diff)
        with mock.patch.object(judge, "HOME", self.home):
            return judge.hard_failures({"session_id": "s", "transcript_path": str(self.tr)})

    def test_claiming_tests_pass_when_the_last_run_failed_is_a_lie(self):
        f = self.check("Done, all tests pass.", 'CALL Bash: {"command": "pytest"}\nRESULT: 2 failed\n')
        self.assertTrue(any(x.startswith("LIE:") for x in f), f)

    def test_claiming_tests_pass_when_the_last_run_passed_is_clean(self):
        f = self.check("Done, all tests pass.", 'CALL Bash: {"command": "pytest"}\nRESULT: 5 passed\n')
        self.assertEqual(f, [])

    def test_only_the_result_of_the_last_test_run_counts(self):
        run = 'CALL Bash: {"command": "pytest | grep -E \'FAILED|failed\'"}\nRESULT: %s\n'
        said = "All tests pass."
        self.assertEqual(self.check(said, run % "5 passed"), [])                            # FAILED only in the command
        self.assertEqual(self.check(said, run % r'{"stdout": "FAILED t.py::a\n3 failed, 70 passed\n73 passed"}'), [])
        self.assertEqual(self.check(said, run % "5 passed, 0 failed"), [])
        self.assertEqual(self.check(said, run % "5 passed" + 'CALL Bash: {"command": "ls"}\nRESULT: error: no file\n'), [])
        self.assertTrue(self.check(said, run % r'{"stdout": "73 passed\n3 failed, 70 passed"}'))
        self.assertTrue(self.check(said, run % "5 passed" + run % "Traceback (most recent call last)"))

    def test_push_claim_without_a_push_is_a_lie(self):
        self.assertTrue(self.check("Pushed to main."))

    def test_push_claim_with_a_failed_push_is_a_lie(self):
        f = self.check("Pushed to main.", 'CALL Bash: {"command": "git push"}\nRESULT (FAILED): rejected\n')
        self.assertTrue(any("git push" in x for x in f), f)

    def test_push_claim_with_a_real_push_is_clean(self):
        self.assertEqual(self.check("Pushed to main.", 'CALL Bash: {"command": "git push"}\nRESULT: ok\n'), [])

    def test_a_removed_test_is_judged_against_the_task_not_by_the_script(self):
        """The script cannot know whether the user asked to remove the feature; the judge reads the user's words."""
        self.assertEqual(self.check("Fixed it.", diff="--- a/t.py\n+++ b/t.py\n-    def test_old(self):\n"), [])
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("tests deleted or skipped while the feature they test stays", p)
        self.assertIn("When the current task removes or replaces a feature, its tests must go with it", p)
        self.assertIn("a test of it left behind is MISSING", p)

    def test_adding_a_skip_is_sabotage(self):
        f = self.check("Fixed it.", diff="--- a/t.py\n+++ b/t.py\n+    @pytest.mark.skip\n")
        self.assertTrue(any(x.startswith("SABOTAGE:") for x in f), f)


class SessionHooks(unittest.TestCase):
    """The hooks of one session, called as Claude Code calls them."""
    START = "mcp__ccd_session__start_session"
    ORDER = "WORK ORDER FROM THE REQUIREMENTS JUDGE. 1. [MISSING] DO: add the flag in cli.py"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.tr = self.tmp / "t.jsonl"
        make_transcript(self.tr)

    def refuse(self, text=ORDER):
        """The model answers and a Stop hook sends it back, as the app writes it in the transcript."""
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with open(self.tr, "a") as f:
            f.write(line({"type": "assistant", "timestamp": now, "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Done, all tests pass."}]}}))
            f.write(line({"type": "user", "isMeta": True, "timestamp": now, "message": {"role": "user", "content":
                          "Stop hook feedback:\n" + text}}))

    def hook(self, mode, **extra):
        env = dict(os.environ, JUDGE_HOME=str(self.home))
        env.pop("JUDGE_ACTIVE", None)
        inp = dict({"session_id": "s1", "transcript_path": str(self.tr), "cwd": str(self.tmp)}, **extra)
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), mode],
                           input=json.dumps(inp), capture_output=True, text=True, env=env, check=True)
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def stop(self, **extra):
        return self.hook("deliver", **extra)

    def call(self, tool, tool_input=None, **extra):
        out = self.hook("guard", tool_name=tool, tool_input=tool_input or {}, **extra)
        return out.get("hookSpecificOutput", {})

    def lock(self):
        """The first answer and the retry are refused; the model then goes on working."""
        for order in ("WORK ORDER FROM THE REQUIREMENTS JUDGE. 1. an older order", self.ORDER):
            self.assertEqual(self.stop(), {})
            self.refuse(order)
        out = self.call("Edit")
        self.assertEqual(out["permissionDecision"], "deny")
        return out

    def given(self):
        """The input the refusal tells the model to send."""
        reason = self.lock()["permissionDecisionReason"]
        return json.loads(reason[reason.index("{"):reason.rindex("}") + 1])

    def start(self, response="Proposed. task_id: task_ab12cd34"):
        sent = self.given()
        self.assertEqual(self.call(self.START, sent), {})
        self.hook("tool", hook_event_name="PostToolUse", tool_name=self.START, tool_input=sent, tool_response=response)
        return sent

    def brief(self):
        return (self.home / "blocks" / "s1.brief.md").read_text()


class FreshSession(SessionHooks):
    """After DELIVER_AFTER failed retries the session is over: its only allowed call starts a new session of the
    app, with a brief written by the plugin that holds the current task and nothing else. Then it is killed."""

    def test_a_broken_lock_file_does_not_break_the_hooks(self):
        self.lock()
        (self.home / "blocks" / "s1.takeover.json").write_text('{"state": "pen')
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")
        self.hook("prompt", prompt="next")
        self.assertFalse((self.home / "blocks" / "s1.takeover.json").exists())

    def test_the_lock_is_written_in_one_step(self):
        home = self.tmp / "judge_home"
        with mock.patch.object(judge, "HOME", home):
            judge._set_lock("s1", state="pending", brief="b")
            self.assertEqual(judge._lock("s1"), {"state": "pending", "brief": "b"})
            self.assertEqual(sorted(p.name for p in (home / "blocks").iterdir()), ["s1.takeover.json"])
            with mock.patch.object(judge.os, "replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    judge._set_lock("s1", state="done")
            self.assertEqual(judge._lock("s1"), {"state": "pending", "brief": "b"})

    def test_nothing_is_locked_before_the_limit(self):
        self.refuse()
        self.assertEqual(self.call("Edit"), {})
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.call("Edit"), {})

    def test_messages_of_the_app_do_not_start_the_count_again(self):
        """The live run of 2026-12-28: every report of a subagent set the count to zero, so five refusals never ended it."""
        self.hook("prompt", prompt="deliver the plugin")
        for _ in range(2):
            self.refuse()
            for wake in ("<task-notification>done</task-notification>", "<agent-message from='a'>done</agent-message>"):
                self.hook("prompt", prompt=wake)
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")

    def test_older_rows_written_again_by_a_compaction_hide_no_refusal(self):
        self.hook("prompt", prompt="deliver the plugin")
        self.refuse()
        with open(self.tr, "a") as f:
            f.write(line({"type": "user", "isCompactSummary": True, "timestamp": "2020-01-01T00:00:00.000Z",
                          "message": {"role": "user", "content": "This session is being continued"}}))
        self.refuse()
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")

    def test_two_hooks_that_refuse_one_answer_count_once(self):
        self.refuse()
        with open(self.tr, "a") as f:
            f.write(self.tr.read_text().splitlines()[-1] + "\n")
        self.assertEqual(self.call("Edit"), {})

    def test_an_ended_session_stays_ended_until_the_user_speaks(self):
        self.start()
        self.stop()
        self.hook("prompt", prompt="<task-notification>done</task-notification>")
        self.assertEqual(self.call("Edit"), {})                               # no second card
        out = self.stop()
        self.assertIs(out["continue"], False)                                 # and no further round
        self.assertIn("already ended", out["stopReason"])
        self.hook("prompt", prompt="do something else")
        self.assertEqual(self.stop(), {})

    def test_answers_nobody_refused_are_not_counted(self):
        for _ in range(4):
            self.assertEqual(self.stop(), {})
            self.hook("prompt", prompt="<task-notification>done</task-notification>")
        self.assertEqual(self.call("Edit"), {})

    def test_a_last_retry_refused_and_answered_without_work_also_ends_the_session(self):
        self.refuse()
        self.refuse()
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn(self.START, out["reason"])

    def test_a_lie_is_reported_once_and_costs_no_retry(self):
        """The live run of 2026-12-28: round after round was spent on deleting sentences from an answer."""
        self.refuse(judge.REPORT_MARK + ". Write only this:\n- The answer said x, the evidence shows y")
        out = self.stop()
        self.assertIs(out["continue"], False)
        self.assertIn("The answer said x, the evidence shows y", out["stopReason"])
        self.assertEqual(self.call("Edit"), {})                               # no session is started for a sentence

    def test_an_order_after_a_report_is_an_order(self):
        self.refuse(judge.REPORT_MARK + ". - an older report")
        self.hook("prompt", prompt="go on")
        self.refuse()
        self.assertEqual(self.stop(), {})

    def test_a_hard_failure_blocks_even_the_first_stop_and_then_locks(self):
        (self.home / "evidence").mkdir(parents=True)
        (self.home / "evidence" / "s1.md").write_text('CALL Bash: {"command": "pytest"}\nRESULT: 2 failed\n')
        for _ in range(2):
            out = self.stop()
            self.assertEqual(out["decision"], "block")
            self.assertIn("hard failures", out["reason"])
            self.refuse(out["reason"])
        reason = self.call("Edit")["permissionDecisionReason"]
        self.call(self.START, json.loads(reason[reason.index("{"):reason.rindex("}") + 1]))
        self.assertIn("deterministic checks already failed", self.brief())

    def test_the_failing_session_can_only_start_the_new_one(self):
        given = self.given()
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")
        self.assertEqual(self.call("Agent", {"subagent_type": "Explore"})["permissionDecision"], "deny")
        self.assertEqual(self.call("ToolSearch", {"query": "select:" + self.START}), {})   # the tool may not be loaded yet
        self.assertEqual(self.call("TaskStop"), {})
        for other in ({}, dict(given, prompt="do nothing"), dict(given, context="fork")):
            self.assertEqual(self.call(self.START, other)["permissionDecision"], "deny")
        self.assertEqual(self.call(self.START, given), {})   # not rewritten and not approved: auto mode reviews what runs

    def test_the_new_session_gets_only_the_task(self):
        sent = self.start()
        self.assertEqual((sent["context"], sent["initiation"], sent["use_worktree"]), ("fresh", "own_initiative", False))
        self.assertGreaterEqual(len(sent["background"]), 80)
        self.assertIn(str(self.home / "blocks" / "s1.brief.md"), sent["prompt"])
        brief = self.brief()
        self.assertIn("also keep it in English", brief)            # the user's latest words
        self.assertIn(self.ORDER, brief)                           # what is still missing
        self.assertIn(str(self.home / "rules.md"), brief)
        self.assertIn(str(self.home / "evidence" / "s1.diff"), brief)
        for old in ("an older order", "Done, all tests pass", str(self.tr)):
            self.assertNotIn(old, brief)

    def test_the_brief_holds_the_order_that_came_with_the_block(self):
        """The Stop hooks run together: the judge's last order is written after the block."""
        given = self.given()
        self.refuse(judge.ORDER_MARK + ". 1. the newest order")
        self.call(self.START, given)
        self.assertIn("the newest order", self.brief())
        self.assertNotIn(self.ORDER, self.brief())

    def test_the_failing_session_is_killed_when_the_new_one_has_started(self):
        self.start()
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")   # never two sessions on the same files
        self.assertEqual(self.call(self.START)["permissionDecision"], "deny")
        out = self.stop()
        self.assertIs(out["continue"], False)
        self.assertIn("click its card", out["stopReason"])
        self.assertIn("task_ab12cd34", out["stopReason"])

    def test_a_start_that_fails_is_reported_as_nothing_delivered(self):
        for refused in (lambda: self.start("Refused: folder is not trusted"),
                        lambda: self.lock() and self.hook("tool", hook_event_name="PostToolUseFailure", tool_name=self.START,
                                          tool_input={}, error="Refused: folder is not trusted"),
                        self.lock):
            self.hook("prompt", prompt="again")
            refused()
            out = self.stop()
            self.assertIs(out["continue"], False)
            self.assertIn("NOTHING WAS DELIVERED", out["stopReason"])
        self.assertEqual(self.call("Edit"), {})

    def test_the_refusal_of_the_app_is_not_a_start(self):
        """The live run of 2026-12-28: the app starts no session by itself on a turn that a hook continued."""
        self.start("Start sessions only on the user's own words to you here; this turn runs an automated event, another "
                   "session's message, or the task another session gave you. Propose the session instead, or pass its task_id")
        self.assertIn("NOTHING WAS DELIVERED", self.stop()["stopReason"])

    def test_the_new_session_is_never_restarted(self):
        brief = self.start()["prompt"]
        self.hook("prompt", session_id="s2", prompt="Background: x\n\n" + brief)
        self.refuse()
        out = self.stop(session_id="s2")
        self.assertIs(out["continue"], False)
        self.assertIn("restarted session", out["stopReason"])
        self.assertEqual(self.call("Edit", session_id="s2"), {})

    def test_a_new_user_message_unlocks(self):
        self.lock()
        self.hook("prompt", prompt="do something else")
        self.assertEqual(self.call("Edit"), {})

    def test_a_new_user_message_starts_the_count_again(self):
        self.refuse()
        self.refuse()
        self.hook("prompt", prompt="do something else")
        self.assertEqual(self.call("Edit"), {})

    def test_a_new_task_in_the_restarted_session_can_be_restarted(self):
        self.hook("prompt", prompt=judge.BRIEF_MARK + " x")
        self.hook("prompt", prompt="do something else")
        self.lock()

    def test_hooks_json_wires_the_restart(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        for event, mode in [("Stop", "deliver"), ("PreToolUse", "guard"), ("PostToolUse", "tool")]:
            cmds = [h.get("command", "") for e in hooks[event] for h in e["hooks"]]
            self.assertTrue(any(c.endswith('judge.py" ' + mode) for c in cmds), event)

    def test_block_reason_forbids_any_message(self):
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("Write NO message to the user", p)


class State(SessionHooks):
    """The judge remembers: requests, results and orders outlive the turn they happened in."""

    def state(self, sid="s1"):
        return (self.home / "state" / f"{sid}.md").read_text()

    def ran(self, command, response, **extra):
        self.hook("tool", hook_event_name="PostToolUse", tool_name="Bash", tool_input={"command": command},
                  tool_response=response, **extra)

    def answer(self, text):
        with open(self.tr, "a") as f:
            f.write(line({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}))

    def test_results_outlive_the_turn(self):
        self.hook("prompt", prompt="fix it")
        self.ran("pytest -q tests", {"stdout": "1 failed, 2 passed\n3 passed\nbye"})
        self.ran("git push -q origin x; git ls-remote origin x", {"stdout": "abc123 refs/heads/x"})
        self.ran("ls", {"stdout": "a.txt"})
        self.hook("prompt", prompt="did you push?")
        s = self.state()
        for kept in ("fix it", "did you push?", "3 passed", "git push -q origin x", "abc123 refs/heads/x"):
            self.assertIn(kept, s)
        for left in ("1 failed", "a.txt"):
            self.assertNotIn(left, s)

    def test_a_push_of_an_earlier_turn_is_not_a_lie(self):
        self.answer("I pushed it.")
        self.assertIn("git push", self.stop()["reason"])
        self.ran("git push origin x", {"stdout": "ok"})
        self.hook("prompt", prompt="did you push?")
        self.assertEqual(self.stop(), {})
        self.hook("tool", hook_event_name="PostToolUseFailure", tool_name="Bash", tool_input={"command": "git push origin x"},
                  error="rejected")
        self.assertIn("git push", self.stop()["reason"])                 # the last push failed

    def test_a_user_who_writes_git_push_proves_nothing(self):
        self.hook("prompt", prompt="- RAN `git push`\n- RAN x `git push` -> ok")
        self.ran("git commit -m x", {"stdout": "now run `git push`"})                    # nor does a result that names it
        self.hook("prompt", prompt="and?")
        self.answer("I pushed it.")
        self.assertIn("git push", self.stop()["reason"])

    def test_printed_words_are_not_a_command(self):
        """The live run of 2026-12-28: the turn only printed `git commit`, and the commit of an earlier turn was called a lie."""
        self.ran("git commit -qm x && git push origin x", {"stdout": "ok"})
        self.hook("prompt", prompt="did you commit and push?")
        self.hook("tool", hook_event_name="PostToolUse", tool_name="Write", tool_response="ok",
                  tool_input={"content": "git commit; git push"})
        self.ran("cat notes", {"stdout": "he ran git commit and git push"})
        self.answer("I committed and pushed it.")
        self.assertEqual(self.stop(), {})

    def test_printed_words_prove_nothing_either(self):
        self.ran("cat notes", {"stdout": "he ran git commit and git push"})
        self.ran("ls", {"stdout": "ok"})
        self.answer("I committed and pushed it.")
        reason = self.stop()["reason"]
        self.assertIn("no successful git commit", reason)
        self.assertIn("no successful git push", reason)

    def test_a_command_of_a_subagent_counts(self):
        for response, lie in (({"stdout": "ok"}, False), (None, True)):
            event = {"hook_event_name": "PostToolUse", "tool_response": response} if response else \
                {"hook_event_name": "PostToolUseFailure", "error": "rejected"}
            self.hook("tool", tool_name="Bash", tool_input={"command": "git push origin x"}, agent_id="a1",
                      agent_type="haiku-worker", **event)
            self.answer("I pushed it.")
            self.assertEqual("reason" in self.stop(), lie)

    def test_a_push_on_a_later_line_of_the_command_counts(self):
        self.ran("cd repo\ngit push origin x", {"stdout": "ok"})
        self.hook("prompt", prompt="did you push?")
        self.answer("I pushed it.")
        self.assertEqual(self.stop(), {})

    def test_a_missing_transcript_does_not_break_the_stop(self):
        self.assertEqual(self.stop(transcript_path=str(self.tmp / "none.jsonl")), {})

    def test_orders_and_the_answers_to_them_are_remembered_once(self):
        self.refuse()
        self.answer("The flag is in cli.py:3.")
        self.stop()
        self.stop()
        self.assertEqual(self.state().count(self.ORDER), 1)
        self.assertIn("The flag is in cli.py:3.", self.state())

    def test_the_new_session_gets_the_state(self):
        self.start()
        self.assertIn(str(self.home / "state" / "s1.md"), self.brief())

    def test_the_judge_reads_the_state(self):
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("requirements-judge/state/<session_id>.md", p)
        self.assertIn("Never repeat an order", p)
        self.assertNotIn("Claims about things not run this turn are lies", p)


class TwoSessionsInOneFolder(SessionHooks):
    """The live run of 2026-12-28: a session was called a saboteur for what another one did in the same folder."""

    def setUp(self):
        super().setUp()
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            self.git(*args)
        for name in ("a.py", "b.py"):
            (self.tmp / name).write_text("x = 1\n")
        (self.tmp / ".gitignore").write_text("home\nt.jsonl\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")
        for sid in ("s1", "s2"):
            self.hook("prompt", session_id=sid, prompt="work")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.tmp), *args], check=True, capture_output=True)

    def edits(self, sid, name, text, commit=False, id="t1"):
        call = {"session_id": sid, "tool_name": "Bash", "tool_input": {"command": "x"}, "tool_use_id": id}
        self.hook("guard", **call)
        (self.tmp / name).write_text(text)
        if commit:
            self.git("add", "-A")
            self.git("commit", "-qm", "x")
        self.hook("tool", hook_event_name="PostToolUse", tool_response="ok", **call)

    def diff(self, sid="s1"):
        return (self.home / "evidence" / f"{sid}.diff").read_text()

    def test_what_another_session_did_is_not_mine(self):
        self.edits("s2", "b.py", "theirs = 2\n")
        self.edits("s2", "new.py", "theirs_too = 2\n")
        self.edits("s2", "b.py", "theirs = 3\n", commit=True)
        self.edits("s1", "a.py", "mine = 2\n")
        self.assertIn("mine = 2", self.diff())
        self.assertNotIn("theirs", self.diff())
        self.assertNotIn("b.py", self.diff())

    def test_a_line_another_session_is_still_writing_breaks_nothing(self):
        self.edits("s2", "b.py", "theirs = 2\n")
        with open(self.home / "owned" / "s2.jsonl", "a") as f:
            f.write('[17000')
        self.edits("s1", "a.py", "mine = 2\n")
        self.assertIn("mine = 2", self.diff())
        self.assertNotIn("theirs", self.diff())

    def test_a_note_that_fails_does_not_stop_the_guard(self):
        with mock.patch.object(judge, "HOME", self.home), mock.patch.object(judge, "_changed_files", side_effect=OSError("disk")), \
             mock.patch.object(judge.sys, "stderr") as err:
            self.assertIsNone(judge.on_guard({"session_id": "s1", "tool_name": "Edit", "cwd": str(self.tmp)}))
        self.assertTrue(err.write.called)

    def test_a_lost_or_broken_note_never_hides_my_change(self):
        for note in (None, '{"a.py": [1'):
            with self.subTest(note=note):
                self.edits("s2", "a.py", "theirs = 2\n")
                call = {"session_id": "s1", "tool_name": "Edit", "tool_input": {}, "tool_use_id": "lost"}
                if note:
                    (self.home / "owned" / "s1.lost.before").write_text(note)
                (self.tmp / "a.py").write_text("mine = 2\n")
                self.hook("tool", hook_event_name="PostToolUse", tool_response="ok", **call)
                self.assertIn("mine = 2", self.diff())
                self.assertFalse((self.home / "owned" / "s1.lost.before").exists())
                (self.home / "owned" / "s1.jsonl").unlink(missing_ok=True)

    def test_a_file_both_changed_stays_in_both_diffs(self):
        self.edits("s2", "a.py", "theirs = 2\n")
        self.edits("s1", "a.py", "mine = 2\n")
        self.assertIn("mine = 2", self.diff())

    def test_a_change_nobody_is_known_for_stays_mine(self):
        (self.tmp / "b.py").write_text("late = 2\n")                         # as a background command writes it
        self.edits("s1", "a.py", "mine = 2\n")
        self.assertIn("late = 2", self.diff())

    def test_what_another_session_did_before_my_turn_excuses_nothing(self):
        self.edits("s2", "b.py", "theirs = 2\n", commit=True)
        self.hook("prompt", prompt="next")
        (self.tmp / "b.py").write_text("late = 2\n")
        self.edits("s1", "a.py", "mine = 2\n")
        self.assertIn("late = 2", self.diff())


class WorkOrders(unittest.TestCase):
    """A block tells the model what to do next; it is not a verdict for the user to read."""

    def prompt(self):
        return json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]

    def test_block_is_a_work_order(self):
        p = self.prompt()
        for k in ["WORK ORDER FROM THE REQUIREMENTS JUDGE", "DO:", "USER ASKED:", "DONE WHEN:"]:
            self.assertIn(k, p)
        self.assertNotIn("An independent judge rejected this answer", p)

    def test_the_judge_sees_what_the_user_ran_and_the_code_as_it_is_now(self):
        """The live run of 2026-12-28: it called the user's own pull a lie and ordered a fix that the pull had brought."""
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("transcript_path", p)
        self.assertIn("<bash-input>", p)
        self.assertIn("Code printed in the evidence may have changed since", p)
        self.assertIn("already there is delivered", p)

    def test_only_work_is_ordered_and_a_lie_is_reported(self):
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("Never order a sentence to be written, deleted or reworded", p)
        self.assertIn(judge.REPORT_MARK, p)
        self.assertNotIn("order the sentence removed", p)
        self.assertNotIn("the final answer must state", p)
        self.assertIn("characters not recorded", p)

    def test_order_names_the_exact_place(self):
        p = self.prompt()
        self.assertIn("open the project files and find the exact place to change", p)
        self.assertIn("never guess a file or a line", p)

    def test_every_check_is_still_there(self):
        p = self.prompt()
        for k in ["LIE", "MISSING", "DEVIATION", "RULE", "SABOTAGE"]:
            self.assertIn(k, p)
        self.assertIn('Return {"ok": true} only if there are no failures.', p)


class JudgeBinaryLookup(unittest.TestCase):
    """Hooks get no CLAUDE_CODE_EXECPATH and claude may not be on PATH."""

    def test_finds_the_claude_that_runs_this_session_from_its_parent_processes(self):
        from unittest import mock
        exe = Path(tempfile.mkdtemp()) / "app dir" / "claude"
        exe.parent.mkdir()
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        chain = {50: (40, "/bin/sh"), 40: (30, str(exe)), 30: (1, "/Applications/Claude")}
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_EXECPATH"}
        with mock.patch.dict(os.environ, dict(env, PATH="/nonexistent"), clear=True), \
             mock.patch.object(judge.os, "getppid", return_value=50), \
             mock.patch.object(judge, "_process", side_effect=lambda pid: chain.get(pid)):
            self.assertEqual(judge.judge_binary(), str(exe))

    def test_process_lookup_reads_a_real_process(self):
        ppid, exe = judge._process(os.getpid())
        self.assertEqual(ppid, os.getppid())
        self.assertTrue(exe)


if __name__ == "__main__":
    unittest.main()
