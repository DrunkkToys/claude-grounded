#!/usr/bin/env python3
"""judge.py TRANSCRIPT: prints what the judge reads, the user's rules and the session in time order."""
import json, os, re, sys
from pathlib import Path

SIZE = 60000  # characters of the session; the user's older messages come on top
THIS_TURN = "=== THE TURN TO JUDGE ==="
NOT_THE_USER = ("<system-reminder", "<command-", "<local-command", "<task-notification", "<agent-message",
                "<side-sessions-event", "<ci-monitor-event", "Another Claude session", "Caveat:",
                "[Request interrupted", "[SYSTEM NOTIFICATION")


def load(path):
    """The rows of the conversation; the app keeps its own records in the same file."""
    rows = []
    for line in path.read_text(errors="replace").split("\n"):
        try:
            row = json.loads(line)
        except ValueError:  # the app is still writing this line
            continue
        if row.get("type") in ("user", "assistant", "attachment"):
            rows.append(row)
    return rows


def blocks(row):
    content = (row.get("message") or {}).get("content")
    return content if isinstance(content, list) else [{"type": "text", "text": content or ""}]


def plain(blocks):
    return "\n".join(b["text"] for b in blocks if b.get("type") == "text").strip()


def cut(text, cap):
    if len(text) <= cap:
        return text
    return f"{text[:cap // 2]} [... {len(text) - cap} characters left out ...] {text[-(cap // 2):]}"


def user_text(row):
    """What the user wrote, or "" for a row of the app, a tool or an agent."""
    sent = row.get("attachment") or {}
    if sent.get("type") == "queued_command":  # written while Claude was working
        text = sent["prompt"] if isinstance(sent["prompt"], str) else plain(sent["prompt"])
    elif row["type"] == "user" and not row.get("isMeta") and not row.get("isCompactSummary"):
        text = plain(blocks(row))
    else:
        return ""
    text = re.sub(r"^\s*(<system-reminder.*?</system-reminder[^>]*>\s*)+", "", text, flags=re.S).strip()
    return "" if text.startswith(NOT_THE_USER) else text


def events(rows, who=""):
    """[(time, text)]: what the user wrote, what Claude said, and every tool call with its result."""
    asked, out = {}, []
    for row in rows:
        time = row.get("timestamp", "")
        if not who and user_text(row):
            out.append((time, f"USER {cut(user_text(row), 6000)}"))
        if not who and row["type"] == "assistant" and plain(blocks(row)):
            out.append((time, f"SAID {plain(blocks(row))}"))
        for b in blocks(row):
            if b.get("type") == "tool_use":
                asked[b["id"]] = f"DID {who}{b['name']} {cut(json.dumps(b['input'], ensure_ascii=False), 1500)}"
            elif b.get("type") == "tool_result" and b["tool_use_id"] in asked:
                said = b.get("content") or ""
                said = said if isinstance(said, str) else plain(said)
                failed = " (FAILED)" if b.get("is_error") else ""
                out.append((time, f"{asked.pop(b['tool_use_id'])}\nRESULT{failed}: {cut(said, 1500)}"))
    return out


def timeline(log):
    happened = events(load(log))
    for agent in (log.with_suffix("") / "subagents").glob("*.jsonl"):
        happened += events(load(agent), "(subagent) ")
    happened.sort(key=lambda event: event[0])
    typed = [i for i, (_, text) in enumerate(happened)
             if text.startswith("USER") and not text.startswith("USER <bash-input>")]
    turn = typed[-1] if typed else 0
    start, size = len(happened), 0
    while start and size + len(happened[start - 1][1]) < SIZE:
        start -= 1
        size += len(happened[start][1])
    parts = [f"{time[:19]} {cut(text, 400)}" for time, text in happened[:start] if text.startswith("USER")][-40:]
    if start:
        parts.append(f"[{start} entries up to here: only the user's messages are shown]")
    if turn < start:  # a long turn: every step of it, the older ones in short
        parts += [THIS_TURN, *(f"{time[:19]} {cut(text, 300)}" for time, text in happened[turn:start])]
    for i, (time, text) in enumerate(happened[start:], start):
        if i == turn:
            parts.append(THIS_TURN)
        parts.append(f"{time[:19]} {text}")
    return "\n\n".join(parts)


def rules():
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    files = [f for f in (home / "CLAUDE.md", Path("CLAUDE.md").resolve()) if f.is_file()]
    return "\n\n".join(f"# {f}\n{f.read_text(errors='replace')}" for f in files)


if __name__ == "__main__":
    log = Path(sys.argv[1])
    if log.is_file():  # sessions opened before an update still call this with the name of an event
        print(f"THE USER'S STANDING RULES\n\n{rules()}\n\nTHE SESSION\n\n{timeline(log)}")
