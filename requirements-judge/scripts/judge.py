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


def put(name, text):
    """In one step: whoever waits for the file never reads half of it."""
    half = FOLDER / f"{name}.half"
    half.write_text(text)
    half.replace(FOLDER / name)


# ---- what the judge reads

def load(path):
    """The rows of the conversation; the app keeps its own records in the same file."""
    rows = []
    for line in open(path, errors="replace"):
        try:
            row = json.loads(line)
        except ValueError:  # the app is still writing this line
            continue
        if row["type"] in ("user", "assistant", "attachment"):
            rows.append(row)
    return rows


def blocks(row):
    content = (row.get("message") or {}).get("content")
    return content if isinstance(content, list) else [{"type": "text", "text": content or ""}]


def plain(blocks):
    return "\n".join(b["text"] for b in blocks if b.get("type") == "text")


def cut(text, cap):
    if len(text) <= cap:
        return text
    return f"{text[:cap // 2]} [... {len(text) - cap} characters left out ...] {text[-(cap // 2):]}"


def user_text(row):
    """What the user wrote, or "" for a row of the app, a tool or an agent."""
    sent = row.get("attachment") or {}
    if sent.get("type") == "queued_command":  # written while the model was working
        text = sent["prompt"]
        text = text if isinstance(text, str) else plain(text)
    elif row.get("type") == "user" and not row.get("isMeta") and not row.get("isCompactSummary"):
        text = plain(blocks(row))
    else:
        return ""
    text = re.sub(r"^\s*(<system-reminder.*?</system-reminder[^>]*>\s*)+", "", text, flags=re.S).strip()
    return "" if text.startswith(NOT_THE_USER) else text


def calls(rows, who=""):
    """Every tool call with its real result: [(time, text)]."""
    asked, out = {}, []
    for row in rows:
        for b in blocks(row):
            if b.get("type") == "tool_use":
                asked[b["id"]] = f"{who}{b['name']} {cut(json.dumps(b['input'], ensure_ascii=False), 3000)}"
            elif b.get("type") == "tool_result" and b["tool_use_id"] in asked:
                said = b.get("content") or ""
                said = said if isinstance(said, str) else plain(said)
                failed = " (FAILED)" if b.get("is_error") else ""
                out.append((row["timestamp"], f"{asked.pop(b['tool_use_id'])}\nRESULT{failed}: {cut(said, 4000)}"))
    return out


def digest(transcript, answer):
    rows = load(transcript)
    messages, turn = [], 0
    for i, row in enumerate(rows):
        text = user_text(row)
        if text:
            messages.append(text)
        if text and row["type"] == "user" and not text.startswith("<bash-input>"):
            turn = i  # where the work on the last message starts
    now = calls(rows[turn:])
    for f in (transcript.with_suffix("") / "subagents").glob("*.jsonl"):
        now += [c for c in calls(load(f), f"SUBAGENT {f.stem}: ") if c[0] >= rows[turn]["timestamp"]]
    return "\n\n".join([
        Path(__file__).with_suffix(".md").read_text(),
        "# THE USER'S MESSAGES, oldest first (<bash-input> = a command the user ran)",
        *(f"- {cut(m, 1000)}" for m in messages[-25:-1]), *(f"- {cut(m, 6000)}" for m in messages[-1:]),
        "# THE ANSWER TO JUDGE", answer,
        "# WHAT RAN IN EARLIER TURNS (shortened)", *(cut(text, 300) for _, text in calls(rows[:turn])[-40:]),
        "# WHAT RAN IN THIS TURN", cut("\n\n".join(text for _, text in sorted(now)), 30000)])


# ---- the report

def shown(report):
    """The report as the user reads it, and whether it has findings."""
    try:
        found = [(f["kind"], f["what"], f["proof"], f["prompt"].strip()) for f in json.loads(report)]
    except (ValueError, TypeError, KeyError, AttributeError):
        return "JUDGE: the report is not in the agreed form. This is what it says:\n\n" + report, True
    if not found:
        return "JUDGE: nothing found.", False
    parts = [f"JUDGE: {len(found)} found. Only you see this. Copy a prompt to use it, or ignore it."]
    for n, (kind, what, proof, prompt) in enumerate(found, 1):
        indented = prompt.replace("\n", "\n    ")
        parts.append(f"{n}. {kind}: {what}\nProof: {proof}\nPrompt to fix it:\n\n    {indented}")
    return "\n\n".join(parts), True


def on_stop(inp):
    if not is_on():
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    put(".gitignore", "*\n")
    reads, says, did = (FOLDER / f"{inp['session_id']}.{end}" for end in ("md", "report", "log"))
    says.unlink(missing_ok=True)
    did.write_text("")
    put(reads.name, digest(Path(inp["transcript_path"]), inp.get("last_assistant_message") or ""))
    until = time.time() + WAIT
    while not says.exists() and time.time() < until:
        time.sleep(0.2)
    if says.exists():
        text, found = shown(says.read_text())
    else:
        text, found = f"JUDGE: it did not answer this time. The commands it ran:\n{did.read_text() or 'none'}", False
    reads.unlink()
    did.unlink()
    says.unlink(missing_ok=True)
    put("report.md", text + "\n")
    out = {"systemMessage": text}
    if found:  # wins over a refusal by the judge: it can never start another round
        out.update({"continue": False, "stopReason": f"The judge has a report for the user: {FOLDER / 'report.md'}"})
    print(json.dumps(out))


def on_report(inp):
    did = FOLDER / f"{inp['session_id']}.log"
    if not inp.get("agent_id", "").startswith("hook-agent") or not did.exists():
        return
    command = inp["tool_input"].get("command", "")
    with open(did, "a") as f:
        f.write(command + "\n")
    report = re.search(r"<<'JUDGE_REPORT'\n(.*?)\nJUDGE_REPORT", command, re.S)
    if report:
        put(f"{inp['session_id']}.report", report.group(1))


if __name__ == "__main__":
    {"stop": on_stop, "report": on_report}[sys.argv[1]](json.load(sys.stdin))
