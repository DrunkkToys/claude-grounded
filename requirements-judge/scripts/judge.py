#!/usr/bin/env python3
"""Requirements judge: it reads the session and talks only to the user.

stop (Stop): writes what the judge reads, waits for its report and shows it to the user.
report (PreToolUse): takes the report from the judge's own command. The judge is the agent hook in hooks.json.
"""
import json, os, re, sys, time
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
FOLDER = PROJECT / ".claude" / "requirements-judge"
WAIT = float(os.environ.get("JUDGE_WAIT", "160"))  # seconds; the judge itself has 150 (hooks.json)
NOT_THE_USER = ("<system-reminder", "<command-", "<local-command", "<task-notification", "<agent-message",
                "<side-sessions-event", "<ci-monitor-event", "Caveat:", "[Request interrupted")


def is_on():
    """Open sessions keep the hooks they started with, so the settings are asked every time."""
    user = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for f in (PROJECT / ".claude/settings.local.json", PROJECT / ".claude/settings.json", user / "settings.json"):
        try:
            plugins = json.loads(f.read_text()).get("enabledPlugins") or {}
        except (OSError, ValueError):
            continue
        for name, on in plugins.items():
            if name.startswith("requirements-judge@"):
                return bool(on)
    return False


# ---- what the judge reads

def rows(path):
    for line in open(path, errors="replace"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def cut(text, cap):
    if len(text) <= cap:
        return text
    return f"{text[:cap // 2]} [... {len(text) - cap} characters left out ...] {text[-(cap // 2):]}"


def user_text(row):
    """What the user wrote, or "" for a row of the app, a tool or an agent."""
    sent = row.get("attachment") or {}
    if sent.get("type") == "queued_command":  # written while the model was working
        text = sent.get("prompt")
    elif row.get("type") == "user" and not row.get("isMeta") and not row.get("isCompactSummary"):
        text = (row.get("message") or {}).get("content")
    else:
        return ""
    if isinstance(text, list):
        text = "\n".join(b.get("text", "") for b in text if isinstance(b, dict) and b.get("type") == "text")
    text = re.sub(r"^\s*(<system-reminder.*?</system-reminder[^>]*>\s*)+", "", str(text or ""), flags=re.S).strip()
    return "" if text.startswith(NOT_THE_USER) else text


def calls(rows, who=""):
    """Every tool call with its real result: [(time, text)]."""
    asked, out = {}, []
    for row in rows:
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                asked[b.get("id")] = f"{who}{b.get('name')} {cut(json.dumps(b.get('input'), ensure_ascii=False), 3000)}"
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in asked:
                said = b.get("content")
                if isinstance(said, list):
                    said = "\n".join(x.get("text", "") for x in said if isinstance(x, dict))
                failed = " (FAILED)" if b.get("is_error") else ""
                out.append((row.get("timestamp") or "", f"{asked.pop(b['tool_use_id'])}\nRESULT{failed}: {cut(str(said), 4000)}"))
    return out


def digest(transcript, answer):
    main = list(rows(transcript))
    words = [(i, t) for i, t in ((i, user_text(r)) for i, r in enumerate(main)) if t]
    typed = [i for i, t in words if main[i].get("type") == "user" and not t.startswith("<bash-input>")]
    turn = typed[-1] if typed else 0
    since = main[turn].get("timestamp") or "" if main else ""
    now = calls(main[turn:])
    for f in sorted((transcript.with_suffix("") / "subagents").glob("*.jsonl")):
        now += [c for c in calls(rows(f), f"SUBAGENT {f.stem}: ") if c[0] >= since]
    return "\n\n".join([
        "# THE USER'S MESSAGES, oldest first (<bash-input> = a command the user ran)", *(f"- {cut(t, 1000)}" for _, t in words[-25:-1]),
        *(f"- {cut(t, 6000)}" for _, t in words[-1:]),
        "# THE ANSWER TO JUDGE", answer,
        "# WHAT RAN IN EARLIER TURNS (shortened)", *(cut(t, 300) for _, t in calls(main[:turn])[-40:]),
        "# WHAT RAN IN THIS TURN", cut("\n\n".join(t for _, t in sorted(now, key=lambda c: c[0])), 30000)])


# ---- the report

def shown(report):
    """The report as the user reads it, and how many findings it has."""
    try:
        found = [(f["kind"], f["what"], f["proof"], f["prompt"]) for f in json.loads(report)]
    except (ValueError, TypeError, KeyError):
        return "JUDGE: the report is not in the agreed form. This is what it says:\n\n" + report, 1
    if not found:
        return "JUDGE: nothing found.", 0
    parts = [f"JUDGE: {len(found)} found. Only you see this. Copy a prompt to use it, or ignore it."]
    for n, (kind, what, proof, prompt) in enumerate(found, 1):
        parts.append(f"{n}. {kind}: {what}\nProof: {proof}\nPrompt to fix it:\n\n    " + str(prompt).strip().replace("\n", "\n    "))
    return "\n\n".join(parts), len(found)


def on_stop(inp):
    if not is_on():
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / ".gitignore").write_text("*\n")
    reads, says = (FOLDER / f"{inp['session_id']}.{end}" for end in ("md", "report"))
    says.unlink(missing_ok=True)
    half = reads.with_suffix(".tmp")
    half.write_text(digest(Path(inp["transcript_path"]), inp.get("last_assistant_message") or ""))
    half.replace(reads)
    until = time.time() + WAIT
    while not says.exists() and time.time() < until:
        time.sleep(0.2)
    text, found = shown(says.read_text()) if says.exists() else ("JUDGE: it did not answer this time.", 0)
    reads.unlink(missing_ok=True)
    says.unlink(missing_ok=True)
    (FOLDER / "report.md").write_text(text + "\n")
    out = {"systemMessage": text}
    if found:  # wins over a refusal by the judge: it can never start another round
        out.update({"continue": False, "stopReason": f"The judge has a report for the user: {FOLDER / 'report.md'}"})
    print(json.dumps(out))


def on_report(inp):
    command = str((inp.get("tool_input") or {}).get("command", ""))
    report = re.search(r"<<'JUDGE_REPORT'\n(.*?)\nJUDGE_REPORT", command, re.S)
    if report and str(inp.get("agent_id", "")).startswith("hook-agent"):
        half = FOLDER / f"{inp['session_id']}.half"
        half.write_text(report.group(1))
        half.replace(FOLDER / f"{inp['session_id']}.report")


if __name__ == "__main__":
    mode = {"stop": on_stop, "report": on_report}.get(sys.argv[1])  # an open session may still have the hooks of an older version
    if mode:
        mode(json.load(sys.stdin))
