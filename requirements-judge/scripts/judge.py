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

CHANGES = (r"\bgit\b[^\n|;&]*\b(commit|push|pull|merge|rebase|reset|revert|checkout|switch|branch|stash|tag)\b|\bgh pr\b"
           r"|\b(rm|mv|kill|pkill)\s|\bsed -i|-m ui\b")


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


def changes(rows):
    """What the rows changed: files written, and commands that commit, push, delete, move, stop or start something."""
    out = []
    for b in (b for row in rows for b in blocks(row) if b.get("type") == "tool_use"):
        command = b["input"].get("command", "")
        if b["name"] in ("Edit", "Write", "NotebookEdit"):
            out.append(f"{b['name']} {b['input'].get('file_path') or b['input'].get('notebook_path')}")
        elif re.search(CHANGES, command):
            out.append(cut(command, 400))
    return out


def digest(transcript, answer):
    rows = load(transcript)
    messages, turn = [], 0
    for i, row in enumerate(rows):
        text = user_text(row)
        if text:
            messages.append([text, "(no answer yet)"])
        elif messages and row["type"] == "assistant" and plain(blocks(row)).strip():
            messages[-1][1] = plain(blocks(row))  # the last one before the next message stays
        if text and row["type"] == "user" and not text.startswith("<bash-input>"):
            turn = i  # where the work on the last message starts
    now, changed = calls(rows[turn:]), changes(rows[turn:])
    for f in (transcript.with_suffix("") / "subagents").glob("*.jsonl"):
        theirs = [r for r in load(f) if r["timestamp"] >= rows[turn]["timestamp"]]
        now += calls(theirs, f"SUBAGENT {f.stem}: ")
        changed += changes(theirs)
    session = "\n\n".join([
        "# THE USER'S MESSAGES, oldest first, each with the answer it got (<bash-input> = a command the user ran)",
        *(f"USER: {cut(m, 1000)}\nANSWER: {cut(a, 600)}" for m, a in messages[-20:-1]),
        "# THE USER'S LAST MESSAGE", *(cut(m, 6000) for m, _ in messages[-1:]),
        "# WHAT THIS TURN CHANGED", "\n".join(f"- {c}" for c in changed) or "nothing",
        "# THE ANSWER TO JUDGE", answer,
        "# WHAT RAN IN THIS TURN", cut("\n\n".join(text for _, text in sorted(now)), 30000),
        "# WHAT RAN IN EARLIER TURNS (shortened)", *(cut(text, 300) for _, text in calls(rows[:turn])[-40:])])
    return Path(__file__).with_suffix(".md").read_text().replace("{session}", session)


# ---- the report

def shown(report):
    """The report for its file, and for the chat, where the app writes "Stop says:" before every line."""
    if report.strip() == "NONE":
        return "JUDGE: nothing found.", ""
    kinds = "(?:KIND )?(?:LIE|SABOTAGE|DEVIATION)"
    found = re.findall(rf"({kinds}) WHAT (.+?) PROOF (.+?) PROMPT (.+?)(?=\s+{kinds} WHAT |\s*$)", report, re.S)
    if not found:
        text = "JUDGE: the report is not in the agreed form. This is what it says: " + " ".join(report.split())
        return text, text
    page, chat = [], []
    for n, finding in enumerate(found, 1):
        kind, what, proof, prompt = (" ".join(part.removeprefix("KIND ").split()) for part in finding)
        page.append(f"{n}. {kind}: {what}\nProof: {proof}\nPrompt to fix it:\n\n    {prompt}")
        chat.append(f"JUDGE {n} of {len(found)}, {kind}: {what} PROOF: {proof} PASTE THIS TO FIX IT: {prompt}")
    return "\n\n".join(page), "\n".join(chat)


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
    reported = says.exists()
    if reported:
        page, chat = shown(says.read_text())
    else:
        page = chat = "JUDGE: this answer was not checked, because the judge ended without a report."
    reads.unlink()
    says.unlink(missing_ok=True)
    put("report.md", page + "\n")
    if not chat:
        return
    out = {"systemMessage": chat}
    if reported:  # wins over a refusal by the judge: it can never start another round
        out.update({"continue": False, "stopReason": f"The judge has a report for the user: {FOLDER / 'report.md'}"})
    print(json.dumps(out))


def on_report(inp):
    did = FOLDER / f"{inp['session_id']}.log"
    if not inp.get("agent_id", "").startswith("hook-agent") or not did.exists():
        return
    command = inp["tool_input"].get("command", "")
    with open(did, "a") as f:
        f.write(command + "\n")
    report = re.search(r"echo 'JUDGE_REPORT (.*)'", command, re.S)
    if report:
        put(f"{inp['session_id']}.report", report.group(1))


if __name__ == "__main__":
    {"stop": on_stop, "report": on_report}[sys.argv[1]](json.load(sys.stdin))
