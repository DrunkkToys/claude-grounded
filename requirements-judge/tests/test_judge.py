import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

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
        self.assertEqual(v, "0.4.1")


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



class TakeOver(unittest.TestCase):
    """After the model fails the judge DELIVER_AFTER times in a row, the plugin stops it and
    a fresh worker model delivers the open requirements itself."""

    def run_deliver(self, home, active, extra=None):
        tmp = home.parent
        log = tmp / "worker_args.txt"
        fake = tmp / "fake_worker.sh"
        fake.write_text("#!/bin/sh\necho \"$@\" > " + str(log) + "\ncat > " + str(tmp / "worker_prompt.txt") +
                        "\necho 'DELIVERED: removed the hardcode, tests pass'\n")
        fake.chmod(0o755)
        env = dict(os.environ, JUDGE_HOME=str(home), JUDGE_WORKER_CMD=str(fake))
        env.pop("JUDGE_ACTIVE", None)
        env.update(extra or {})
        tr = tmp / "t.jsonl"
        make_transcript(tr)
        inp = {"session_id": "s1", "transcript_path": str(tr), "cwd": str(tmp), "stop_hook_active": active}
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "judge.py"), "deliver"],
                           input=json.dumps(inp), capture_output=True, text=True, env=env)
        return r, tmp

    def test_first_stop_does_not_take_over(self):
        home = Path(tempfile.mkdtemp()) / "home"
        r, tmp = self.run_deliver(home, False)
        self.assertFalse((tmp / "worker_prompt.txt").exists())

    def test_takes_over_after_two_failed_retries(self):
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_deliver(home, False)
        r1, tmp = self.run_deliver(home, True)
        self.assertFalse((tmp / "worker_prompt.txt").exists())
        r2, tmp = self.run_deliver(home, True)
        prompt = (tmp / "worker_prompt.txt").read_text()
        self.assertIn("requirements/project.md", prompt)
        self.assertIn(str(tmp / "t.jsonl"), prompt)
        self.assertIn("DELIVERED", json.loads(r2.stdout)["stopReason"])
        self.assertIn("took over", json.loads(r2.stdout)["stopReason"])

    def test_counter_resets_after_take_over_and_on_a_clean_stop(self):
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_deliver(home, True)
        self.run_deliver(home, True)
        (home.parent / "worker_prompt.txt").unlink()
        self.run_deliver(home, True)
        self.assertFalse((home.parent / "worker_prompt.txt").exists())
        self.run_deliver(home, False)
        self.run_deliver(home, True)
        self.assertFalse((home.parent / "worker_prompt.txt").exists())

    def test_worker_is_not_judged_by_itself(self):
        home = Path(tempfile.mkdtemp()) / "home"
        self.run_deliver(home, True, {"JUDGE_ACTIVE": "1"})
        r, tmp = self.run_deliver(home, True, {"JUDGE_ACTIVE": "1"})
        self.assertFalse((tmp / "worker_prompt.txt").exists())

    def test_hooks_json_runs_deliver_on_stop(self):
        stop = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"]
        cmds = [h.get("command", "") for e in stop for h in e["hooks"]]
        self.assertTrue(any(c.endswith("judge.py\" deliver") for c in cmds), cmds)



class SilenceAndKill(unittest.TestCase):
    """A blocked model may not write to the user until the work is done; a model that keeps failing is killed."""

    def test_block_reason_forbids_any_message(self):
        p = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["prompt"]
        self.assertIn("Write NO message to the user", p)

    def test_take_over_kills_the_failing_model(self):
        home = Path(tempfile.mkdtemp()) / "home"
        TakeOver.run_deliver(self, home, True)
        r, _ = TakeOver.run_deliver(self, home, True)
        out = json.loads(r.stdout)
        self.assertIs(out["continue"], False)
        self.assertIn("DELIVERED", out["stopReason"])



class WorkerStarts(unittest.TestCase):
    """The worker must really start: hooks get no CLAUDE_CODE_EXECPATH and claude may not be on PATH."""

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

    def test_worker_that_fails_is_not_reported_as_a_take_over(self):
        home = Path(tempfile.mkdtemp()) / "home"
        bad = home.parent / "bad_worker.sh"
        bad.write_text("#!/bin/sh\ncat >/dev/null\necho 'Not logged in'\nexit 1\n")
        bad.chmod(0o755)
        extra = {"JUDGE_WORKER_CMD": str(bad)}
        TakeOver.run_deliver(self, home, True, extra)
        r, _ = TakeOver.run_deliver(self, home, True, extra)
        out = json.loads(r.stdout)
        self.assertIs(out["continue"], False)
        self.assertIn("NOTHING WAS DELIVERED", out["stopReason"])
        self.assertIn("Not logged in", out["stopReason"])
        self.assertNotIn("took over", out["stopReason"])


if __name__ == "__main__":
    unittest.main()
