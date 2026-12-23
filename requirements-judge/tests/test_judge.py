import json, os, subprocess, sys, tempfile, unittest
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
        self.assertEqual(v, "0.7.0")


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

    def test_requests_from_earlier_sessions_are_read(self):
        self.assertIn("requirements/project.md", self.stop_prompt())

    def test_prompt_goes_to_project_ledger_too(self):
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_mode("prompt", {"session_id": "s1", "prompt": "remove the hardcode"}, home)
        self.run_mode("prompt", {"session_id": "s2", "prompt": "fix the bug"}, home)
        led = (home / "requirements" / "project.md").read_text()
        self.assertIn("remove the hardcode", led)
        self.assertIn("fix the bug", led)
        self.assertIn("session s1", led)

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

    def test_push_claim_without_a_push_is_a_lie(self):
        self.assertTrue(self.check("Pushed to main."))

    def test_push_claim_with_a_failed_push_is_a_lie(self):
        f = self.check("Pushed to main.", 'CALL Bash: {"command": "git push"}\nRESULT (FAILED): rejected\n')
        self.assertTrue(any("git push" in x for x in f), f)

    def test_push_claim_with_a_real_push_is_clean(self):
        self.assertEqual(self.check("Pushed to main.", 'CALL Bash: {"command": "git push"}\nRESULT: ok\n'), [])

    def test_deleting_a_test_is_sabotage(self):
        f = self.check("Fixed it.", diff="--- a/t.py\n+++ b/t.py\n-    def test_old(self):\n")
        self.assertTrue(any(x.startswith("SABOTAGE:") and "test_old" in x for x in f), f)

    def test_adding_a_skip_is_sabotage(self):
        f = self.check("Fixed it.", diff="--- a/t.py\n+++ b/t.py\n+    @pytest.mark.skip\n")
        self.assertTrue(any(x.startswith("SABOTAGE:") for x in f), f)


class TakeOver(unittest.TestCase):
    """After DELIVER_AFTER failed retries the model is locked: its only allowed call starts the control
    agent, a subagent that uses the session's own sign-in. When that agent ends, the model is killed."""
    WORKER = "requirements-judge:deliverer"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.tr = self.tmp / "t.jsonl"
        make_transcript(self.tr)

    def hook(self, mode, **extra):
        env = dict(os.environ, JUDGE_HOME=str(self.home))
        env.pop("JUDGE_ACTIVE", None)
        inp = dict({"session_id": "s1", "transcript_path": str(self.tr), "cwd": str(self.tmp)}, **extra)
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), mode],
                           input=json.dumps(inp), capture_output=True, text=True, env=env, check=True)
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def stop(self, active=True):
        return self.hook("deliver", stop_hook_active=active)

    def call(self, tool, tool_input=None, **extra):
        out = self.hook("guard", tool_name=tool, tool_input=tool_input or {}, **extra)
        return out.get("hookSpecificOutput", {})

    def lock(self):
        self.stop(False)
        self.assertEqual(self.stop(), {})
        return self.stop()

    def test_a_broken_lock_file_does_not_break_the_hooks(self):
        self.lock()
        (self.home / "blocks" / "s1.takeover.json").write_text('{"state": "run')
        self.assertEqual(self.call("Edit"), {})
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
                    judge._set_lock("s1", state="running")
            self.assertEqual(judge._lock("s1"), {"state": "pending", "brief": "b"})

    def test_nothing_is_locked_before_the_limit(self):
        self.stop(False)
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.call("Edit"), {})

    def test_a_hard_failure_blocks_even_the_first_stop_and_then_locks(self):
        (self.home / "evidence").mkdir(parents=True)
        (self.home / "evidence" / "s1.md").write_text('CALL Bash: {"command": "pytest"}\nRESULT: 2 failed\n')
        first = self.stop(False)
        self.assertEqual(first["decision"], "block")
        self.assertIn("hard failures", first["reason"])
        locked = self.stop()
        self.assertEqual(locked["decision"], "block")
        self.assertIn("locked", locked["reason"])
        brief = json.loads((self.home / "blocks" / "s1.takeover.json").read_text())["brief"]
        self.assertIn("deterministic checks already failed", brief)

    def test_a_clean_stop_resets_the_count(self):
        self.stop()
        self.stop(False)
        self.assertEqual(self.stop(), {})

    def test_failing_model_is_told_to_start_the_control_agent(self):
        out = self.lock()
        self.assertEqual(out["decision"], "block")
        self.assertIn(self.WORKER, out["reason"])

    def test_locked_model_can_only_start_the_control_agent(self):
        self.lock()
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")
        self.assertEqual(self.call("Agent", {"subagent_type": "Explore"})["permissionDecision"], "deny")
        ok = self.call("Agent", {"subagent_type": self.WORKER, "prompt": "do nothing", "description": "d"})
        self.assertEqual(ok["permissionDecision"], "allow")

    def test_the_brief_comes_from_the_plugin_not_from_the_failing_model(self):
        self.lock()
        ok = self.call("Agent", {"subagent_type": self.WORKER, "prompt": "do nothing", "description": "d"})
        self.assertNotIn("do nothing", ok["updatedInput"]["prompt"])
        self.assertIn("requirements/project.md", ok["updatedInput"]["prompt"])
        self.assertIn(str(self.tr), ok["updatedInput"]["prompt"])
        self.assertEqual(ok["updatedInput"]["subagent_type"], self.WORKER)

    def test_the_control_agent_itself_is_not_locked(self):
        self.lock()
        self.assertEqual(self.call("Edit", agent_id="a1"), {})

    def test_model_is_killed_with_the_report_when_the_control_agent_ends(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        running = self.stop(False)
        self.assertIs(running["continue"], False)
        self.assertIn("still working", running["stopReason"])
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")
        self.hook("worker_done", agent_type="Explore", last_assistant_message="other agent")
        self.assertIn("still working", self.stop(False)["stopReason"])
        self.hook("worker_done", agent_type=self.WORKER, last_assistant_message="DELIVERED: app.py:1")
        done = self.stop(False)
        self.assertIs(done["continue"], False)
        self.assertIn("DELIVERED: app.py:1", done["stopReason"])
        self.assertEqual(self.call("Edit"), {})

    def test_worker_done_accepts_the_plain_agent_name(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        self.hook("worker_done", agent_type="deliverer", last_assistant_message="DELIVERED: app.py:1")
        self.assertIn("DELIVERED: app.py:1", self.stop(False)["stopReason"])

    def test_a_crashed_worker_stops_locking_the_tools(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        self.assertEqual(self.call("Edit")["permissionDecision"], "deny")
        lock = json.loads((self.home / "blocks" / "s1.takeover.json").read_text())
        (self.home / "blocks" / "s1.takeover.json").write_text(json.dumps(dict(lock, since=0)))
        self.assertEqual(self.call("Edit"), {})
        self.assertFalse((self.home / "blocks" / "s1.takeover.json").exists())

    def test_task_stop_is_never_denied(self):
        self.lock()
        self.assertEqual(self.call("TaskStop"), {})

    def test_takeovers_are_capped_so_the_session_is_never_locked_forever(self):
        blocks = self.home / "blocks"
        blocks.mkdir(parents=True, exist_ok=True)
        (blocks / "s1.retries").write_text("1")
        (blocks / "s1.takeovers").write_text(str(judge.MAX_TAKEOVERS))
        out = self.stop()
        self.assertIn("giving up", out.get("systemMessage", ""))
        self.assertNotIn("decision", out)
        self.assertFalse((blocks / "s1.takeover.json").exists())

    def test_a_finished_takeover_resets_the_retries(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        self.hook("worker_done", agent_type=self.WORKER, last_assistant_message="done")
        (self.home / "blocks" / "s1.retries").write_text("1")
        self.stop(False)
        self.assertFalse((self.home / "blocks" / "s1.retries").exists())

    def test_a_control_agent_that_crashes_without_a_report_does_not_lock_the_model_forever(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        lock = json.loads((self.home / "blocks" / "s1.takeover.json").read_text())
        self.assertEqual(lock["state"], "running")
        self.assertIn("since", lock)
        (self.home / "blocks" / "s1.takeover.json").write_text(json.dumps(dict(lock, since=0)))   # it crashed long ago
        out = self.stop(False)
        self.assertIs(out["continue"], False)
        self.assertIn("NOTHING WAS DELIVERED", out["stopReason"])
        self.assertIn("without a report", out["stopReason"])
        self.assertFalse((self.home / "blocks" / "s1.takeover.json").exists())

    def test_control_agent_that_cannot_start_is_reported_as_nothing_delivered(self):
        self.lock()
        self.call("Agent", {"subagent_type": self.WORKER, "prompt": "x"})
        self.hook("tool", hook_event_name="PostToolUseFailure", tool_name="Agent",
                  tool_input={"subagent_type": self.WORKER}, error="agent type not found")
        out = self.stop()
        self.assertIs(out["continue"], False)
        self.assertIn("NOTHING WAS DELIVERED", out["stopReason"])
        self.assertIn("agent type not found", out["stopReason"])

    def test_model_that_refuses_to_start_it_is_killed(self):
        self.lock()
        out = self.stop()
        self.assertIs(out["continue"], False)
        self.assertIn("NOTHING WAS DELIVERED", out["stopReason"])

    def test_a_new_user_message_unlocks(self):
        self.lock()
        self.hook("prompt", prompt="do something else")
        self.assertEqual(self.call("Edit"), {})

    def test_hooks_json_wires_the_take_over(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        for event, mode in [("Stop", "deliver"), ("PreToolUse", "guard"), ("SubagentStop", "worker_done")]:
            cmds = [h.get("command", "") for e in hooks[event] for h in e["hooks"]]
            self.assertTrue(any(c.endswith('judge.py" ' + mode) for c in cmds), event)

    def test_the_plugin_ships_the_control_agent(self):
        text = (ROOT / "agents" / "deliverer.md").read_text()
        self.assertIn("name: deliverer", text)

    def test_block_reason_forbids_any_message(self):
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("Write NO message to the user", p)


class WorkOrders(unittest.TestCase):
    """A block tells the model what to do next; it is not a verdict for the user to read."""

    def prompt(self):
        return json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]

    def test_block_is_a_work_order(self):
        p = self.prompt()
        for k in ["WORK ORDER FROM THE REQUIREMENTS JUDGE", "DO:", "USER ASKED:", "DONE WHEN:"]:
            self.assertIn(k, p)
        self.assertNotIn("An independent judge rejected this answer", p)

    def test_order_names_the_exact_place(self):
        p = self.prompt()
        self.assertIn("open the project files and find the exact place to change", p)
        self.assertIn("never guess a file or a line", p)

    def test_every_check_is_still_there(self):
        p = self.prompt()
        for k in ["LIE", "MISSING", "DEVIATION", "RULE", "SABOTAGE"]:
            self.assertIn(k, p)
        self.assertIn('Return {"ok": true} only if there are no failures.', p)

    def test_control_agent_gets_the_last_work_order(self):
        text = judge.worker_prompt({"transcript_path": "/t.jsonl"})
        self.assertIn("WORK ORDER FROM THE REQUIREMENTS JUDGE", text)
        self.assertIn("/t.jsonl", text)
        self.assertIn("nothing outside them", text)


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
