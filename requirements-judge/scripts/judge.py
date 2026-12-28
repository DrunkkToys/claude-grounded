#!/usr/bin/env python3
"""Requirements judge: no model runs here and none can send Claude back.

prompt (UserPromptSubmit): saves the user's words.
tool (PostToolUse): records what really ran and what it said.
stop (Stop): compares what the answer claims with what ran. A claim the record disproves goes back once;
after that the session is over and may only put up the card for a new one, with nothing but the task.
guard (PreToolUse): holds a session that is over to that one call.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

HOME = Path(os.environ.get("JUDGE_HOME", Path.home() / ".claude" / "requirements-judge"))
START = "mcp__ccd_session__start_session"  # the app's own tool: the new session has the user's sign-in, a CLI process has not
BRIEF_MARK = "TASK HANDED OVER BY THE REQUIREMENTS JUDGE"  # tells a restarted session from one the user opened
NOT_THE_USER = ("<system-reminder", "<command-", "<local-command", "<task-notification", "<agent-message",
                "<side-sessions-event", "<ci-monitor-event", "<bash-input", "<bash-stdout", "<bash-stderr",
                "Caveat:", "[Request interrupted", "/requirements-judge:")

TEST_CMD = r"(?i)\b(pytest|py\.test|unittest|npm (?:run )?test|yarn test|pnpm test|jest|vitest|go test|cargo test|rspec|phpunit|make test|tox|nox)\b"
TEST_SUMMARY = r"(?i)\b\d+ (?:passed|failed)\b|(?-i:^FAILED \(|^OK\b)"
TEST_FAILED = r"(?i)\b[1-9]\d* (?:failed|errors?)\b|(?-i:^FAILED \()"
GIT = r"\bgit (?:-C \S+ )?"
KEPT_CMD = GIT + r"(?:push|commit|merge|ls-remote)\b|\bgh pr\b"
GIT_FAILED = r"(?i)\[(?:remote )?rejected\]|\bfatal:|\berror: |nothing to commit"
SAYS_TESTS_PASS = r"(?i)\b(?:all )?tests? (?:now |all )?(?:pass|passing|are green)\b|\bsuite (?:passes|is (?:green|passing))\b|\ball green\b"
SAYS_PUSHED = r"(?i)\b(?:pushed|push succeeded|on the remote)\b"
SAYS_COMMITTED = r"(?i)\bcommitted\b"
NO_CLAIM = r"(?i)\b(?:not|never|nothing|none|no|cannot|without|if|when|once|until|unless|before|after|will|would|should|must|claim\w*|checks?|checked|by you|you (?:already )?(?:pushed|committed))\b|n't\b|\?"


# ---- the user's words and the answer

def load_rows(path):
    rows = []
    for ln in Path(path).read_text(errors="replace").splitlines():
        try:
            rows.append(json.loads(ln))
        except ValueError:
            pass
    return rows


def _transcript(inp):
    try:
        return load_rows(inp["transcript_path"])
    except (KeyError, OSError):
        return []


def user_text(text):
    """What the user wrote, or "" for a message the app or an agent sent."""
    text = re.sub(r"^\s*(<system-reminder>.*?</system-reminder>\s*)+", "", text, flags=re.S)
    return "" if text.lstrip().startswith(NOT_THE_USER) else text.strip()


def final_answer(inp):
    if inp.get("last_assistant_message"):
        return inp["last_assistant_message"]
    for r in reversed(_transcript(inp)):
        c = (r.get("message") or {}).get("content")
        if r.get("type") == "assistant" and isinstance(c, list):
            text = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
            if text.strip():
                return text
    return ""


# ---- the record of the session

def _file(kind, sid, end="md"):
    f = HOME / kind / f"{sid}.{end}"
    f.parent.mkdir(parents=True, exist_ok=True)
    return f


def _read(f):
    return f.read_text(errors="replace") if f.exists() else ""


def _remember(sid, kind, text):
    """One entry of the session's state: what the user asked and what ran. It is never wiped."""
    f = _file("state", sid)
    entry = f"- {kind} {time.strftime('%Y-%m-%d %H:%M:%S')} " + text.strip().replace("\n", "\n  ")  # indented: no text can pass for an entry
    with open(f, "a") as out:
        out.write(entry + "\n")


def _kept(text, cap):
    """The text, or both its ends and how much is missing between them."""
    if len(text) <= cap:
        return text
    half = cap // 2
    return f"{text[:half]} [... {len(text) - 2 * half} characters not recorded ...] {text[-half:]}"


def _git(cwd, *args):
    try:
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return ""


def repo_diff(cwd, base, cap=200000):
    """Every change of the folder since the commit `base`, committed or not."""
    root = _git(cwd, "rev-parse", "--show-toplevel").strip()
    if not root:
        return ""
    base = base or "HEAD"
    s = _git(root, "status", "--short") + "\n" + _git(root, "diff", "--stat", base) + "\n" + _git(root, "diff", base)
    for name in _git(root, "ls-files", "--others", "--exclude-standard").splitlines():
        p = Path(root) / name
        try:
            if p.is_file() and p.stat().st_size <= cap:
                s += f"\n--- new file: {name}\n" + p.read_text(errors="replace")
        except OSError:
            pass
        if len(s) > cap:
            break
    return s if len(s) <= cap else s[:cap] + "\nDIFF TRUNCATED: read the changed files listed above\n"


def on_prompt(inp):
    sid, text = inp["session_id"], user_text(inp.get("prompt", ""))
    if not text:
        return
    now, cwd = time.strftime("%Y-%m-%d %H:%M:%S"), inp.get("cwd") or os.getcwd()
    rules = [Path(os.environ.get("JUDGE_GLOBAL_RULES", Path.home() / ".claude" / "CLAUDE.md")), HOME.parent.parent / "CLAUDE.md"]
    (HOME / "rules.md").write_text("# Standing rules of the user\n\n" + "\n\n".join(f"## {f}\n{_read(f)}" for f in rules if f.is_file()))
    with open(_file("requirements", sid), "a") as f:
        f.write(f"\n## {now}\n{text}\n")
    _remember(sid, "USER", text[:2000])
    _file("evidence", sid).write_text(f"# Evidence for prompt at {now}\n")
    _file("evidence", sid, "head").write_text(_git(cwd, "rev-parse", "HEAD").strip())  # where the diff of this task starts
    _file("blocks", sid, "json").unlink(missing_ok=True)  # the user speaks: a new start
    if BRIEF_MARK in text:
        _set_end(sid, "restarted")


def on_tool(inp):
    sid = inp["session_id"]
    failed = inp.get("hook_event_name") == "PostToolUseFailure" or "error" in inp
    said = inp.get("error") if failed else inp.get("tool_response")
    said = said if isinstance(said, str) else json.dumps(said)
    who = f"SUBAGENT {inp.get('agent_type') or 'agent'} ({inp['agent_id']}) " if inp.get("agent_id") else ""
    with open(_file("evidence", sid), "a") as f:
        f.write(f"\n{who}CALL {inp.get('tool_name')}: {_kept(json.dumps(inp.get('tool_input')), 4000)}\n"
                f"{'RESULT (FAILED)' if failed else 'RESULT'}: {_kept(said, 6000)}\n")
    command = str((inp.get("tool_input") or {}).get("command", ""))
    test = re.search(TEST_CMD, command)
    if not failed and (test or re.search(KEPT_CMD, command) and not re.search(GIT_FAILED, said)):
        _remember(sid, "RAN", f"`{command[:400]}` -> {(_test_result(said) if test else said)[-600:]}")
    if inp.get("tool_name") == START and not inp.get("agent_id") and _end(sid).get("state") == "ended":
        started = not failed and re.search(r"\btask_(?!id\b)\w", said)  # a refusal is also a normal result, without the id of a card
        _set_end(sid, "started" if started else "ended", detail=said[:2000])
    if not failed:
        _file("evidence", sid, "diff").write_text(repo_diff(inp.get("cwd") or os.getcwd(), _read(_file("evidence", sid, "head")).strip()))


# ---- what the answer claims against what ran

def _claims(answer, pattern):
    """A sentence states it as done: not denied, not asked, not conditional."""
    return any(re.search(pattern, s) and not re.search(NO_CLAIM, s) for s in re.split(r"(?<=[.!?])\s+|\n", answer))


def _last_run(evidence, command):
    """The result of the last shell command of the turn that matches, or None: only what ran counts, never printed words."""
    for call in reversed(re.split(r"\n(?=(?:SUBAGENT [^\n]* )?CALL )", "\n" + evidence)):
        ran, _, result = call.partition("\nRESULT")
        ran = ran.replace("\\n", "\n")  # the lines of a command, as the shell saw them
        if re.search(r"^\n?(?:SUBAGENT [^\n]* )?CALL Bash", ran) and re.search(command, ran):
            return result
    return None


def _test_result(result):
    """The last line in which a test run sums itself up, or "": anything else it printed proves nothing."""
    return next((ln for ln in reversed(re.split(r"\\n|\n", result)) if re.search(TEST_SUMMARY, ln)), "")


def _did(inp, evidence, command):
    """The git command worked: its last run in this turn, or else one the state remembers, or the user ran it."""
    result = _last_run(evidence, command)
    if result is not None and not result.startswith(" (FAILED)") and not re.search(GIT_FAILED, result):
        return True
    ran = []
    if result is None:
        entries = re.split(r"\n(?=- [A-Z]+ )", _read(_file("state", inp["session_id"])))
        ran = [e.split("` -> ")[0] for e in entries if e.startswith("- RAN ")]
    for row in _transcript(inp):
        said = (row.get("message") or {}).get("content")
        if row.get("type") == "user" and isinstance(said, str) and said.startswith("<bash-input>"):
            ran.append(said.split("</bash-input>")[0])
    return any(re.search(command, r) for r in ran)


def false_claims(inp):
    """What the answer says and the record disproves."""
    sid, answer = inp["session_id"], final_answer(inp)
    evidence = _read(_file("evidence", sid))
    out = []
    tests = _test_result(_last_run(evidence, TEST_CMD) or "")
    if re.search(TEST_FAILED, tests) and _claims(answer, SAYS_TESTS_PASS):
        out.append(f"The answer says the tests pass. The last test run failed: `{tests.strip()[-300:]}`. Fix the cause and run them again.")
    if _claims(answer, SAYS_PUSHED) and not _did(inp, evidence, GIT + "push"):
        out.append("The answer says it was pushed. No successful `git push` ran. Push it.")
    if _claims(answer, SAYS_COMMITTED) and not _did(inp, evidence, GIT + "commit"):
        out.append("The answer says it was committed. No successful `git commit` ran. Commit it.")
    return out


# ---- one retry, then the end of the session

def _end(sid):
    """{state, detail}: restarted = this session is the new one; retried = sent back once; ended = it may only put up the
    card; started = the card is up; over = the user was told. Empty = none of it."""
    try:
        return json.loads(_file("blocks", sid, "json").read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _set_end(sid, state, **more):
    f = _file("blocks", sid, "json")
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dict(_end(sid), state=state, **more)))
    os.replace(tmp, f)


def _start_input(sid):
    """The one call an ended session may make: a card the user clicks. The app starts no session by itself on a turn a hook continued."""
    return {"title": "Deliver the task the last session failed", "initiation": "own_initiative", "context": "fresh",
            "use_worktree": False, "prompt": f"{BRIEF_MARK}. Read {_file('blocks', sid, 'brief.md')} and do what it says.",
            "background": "The user's requirements judge stopped the session that worked on this task after repeated "
                          "failures. The brief holds the whole task; nothing else from that session is needed."}


def _brief(sid, false):
    task = re.split(r"\n(?=## \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\n)", _read(_file("requirements", sid)))[-1]
    return "\n\n".join([
        BRIEF_MARK + ". The session before you failed this task and was stopped. Do the work yourself, with real changes.",
        "THE USER'S REQUEST, verbatim:\n" + task,
        "WHAT IT CLAIMED AND DID NOT DO:\n- " + "\n- ".join(false),
        f"Read first: {HOME / 'rules.md'} (the user's standing rules) and {_file('evidence', sid, 'diff')} (every change of the folder since "
        "the task began, other sessions' included). Check the git branch before you edit. If the request refers to something said or "
        f"done before, search for it in {_file('state', sid)}; anything else there is not your task."])


def _tell_user(text):
    print(json.dumps({"continue": False, "stopReason": f"REQUIREMENTS JUDGE: {text}"}))


def _send_back(text):
    print(json.dumps({"decision": "block", "reason": text}))


def on_stop(inp):
    sid = inp["session_id"]
    end = _end(sid)
    state = end.get("state")
    if state == "over":
        return
    if state in ("ended", "started"):
        _set_end(sid, "over")
        _tell_user("A new session is ready with only your task: click its card to start it." if state == "started" else
                   "The session was stopped for false claims, and the card for a new one was not put up. " + end.get("detail", ""))
        return
    false = false_claims(inp)
    if not false:
        return
    listed = "\n- " + "\n- ".join(false)
    if not end.get("retried"):
        _set_end(sid, "retried", retried=True, restarted=state == "restarted")
        _send_back("What you claim did not happen. Do it now; if you cannot, tell the user so." + listed)
    elif end.get("restarted"):
        _set_end(sid, "over")
        _tell_user("The new session claimed again what did not happen:" + listed)
    else:
        _file("blocks", sid, "brief.md").write_text(_brief(sid, false))
        _set_end(sid, "ended")
        _send_back(f"You claimed again what did not happen. This session is over. Its only allowed call is {START} (load it with "
                   f"ToolSearch if needed). Make it now with exactly this input, and write nothing: {json.dumps(_start_input(sid))}")


def on_guard(inp):
    sid, tool = inp["session_id"], inp.get("tool_name")
    state = _end(sid).get("state")
    if inp.get("agent_id") or state not in ("ended", "started") or tool in ("TaskStop", "ToolSearch"):
        return
    if state == "ended" and tool == START and inp.get("tool_input") == _start_input(sid):
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                      "permissionDecisionReason": f"This session was ended by the requirements judge. Only {START} may be called, "
                      f"once, with exactly this input: {json.dumps(_start_input(sid))}"}}))


def main():
    global HOME
    inp = dict({"session_id": "unknown"}, **json.loads(sys.stdin.read() or "{}"))
    if not os.environ.get("JUDGE_HOME"):
        HOME = Path(os.environ.get("CLAUDE_PROJECT_DIR") or inp.get("cwd") or os.getcwd()) / ".claude" / "requirements-judge"
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / ".gitignore").write_text("*\n")
    {"prompt": on_prompt, "tool": on_tool, "stop": on_stop, "guard": on_guard}[sys.argv[1]](inp)


if __name__ == "__main__":
    main()
