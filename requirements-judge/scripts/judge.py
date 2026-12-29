#!/usr/bin/env python3
"""Writes the last working session of this project as one readable file and prints its path.

judge.py [session id]    without an id: the newest session that is not itself a judge's
"""
import json, os, re, sys, tempfile
from pathlib import Path

SIZE = 40000  # characters of the newest part, kept whole; with the user's older messages the file still fits in one read
NOT_THE_USER = ("<system-reminder", "<command-", "<local-command", "<task-notification", "<agent-message",
                "<side-sessions-event", "<ci-monitor-event", "Caveat:", "[Request interrupted")


def load(path):
    """The rows of the conversation; the app keeps its own records in the same file."""
    rows = []
    for line in open(path, errors="replace"):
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
                asked[b["id"]] = f"DID {who}{b['name']} {cut(json.dumps(b['input'], ensure_ascii=False), 600)}"
            elif b.get("type") == "tool_result" and b["tool_use_id"] in asked:
                said = b.get("content") or ""
                said = said if isinstance(said, str) else plain(said)
                failed = " (FAILED)" if b.get("is_error") else ""
                out.append((time, f"{asked.pop(b['tool_use_id'])}\nRESULT{failed}: {cut(said, 600)}"))
    return out


def is_a_judges(path):
    """Whether the session began with this plugin's command."""
    first = next((plain(blocks(r)) for r in load(path) if r["type"] == "user" and not r.get("isMeta")), "")
    return bool(re.search(r"<command-name>/(requirements-judge:)?judge</command-name>", first))


def find(wanted):
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    newest = sorted(folder.glob(f"{wanted}*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    return next((f for f in newest if wanted or not is_a_judges(f)), None)


def main(wanted=""):
    log = find(wanted)
    if not log:
        return f"No session {wanted} of {os.getcwd()} found.".replace("  ", " ")
    happened = events(load(log))
    for agent in (log.with_suffix("") / "subagents").glob("*.jsonl"):
        happened += events(load(agent), "(subagent) ")
    happened.sort()
    size, start = 0, len(happened)
    while start and size + len(happened[start - 1][1]) < SIZE:
        start -= 1
        size += len(happened[start][1])
    orders = [(time, cut(text, 400)) for time, text in happened[:start] if text.startswith("USER")][-30:]
    if start:
        orders.append(("", f"[of the {start} entries up to here only the user's messages are shown; the rest is only in the full log]"))
    out = Path(tempfile.gettempdir()) / f"judge-{log.stem}.md"
    out.write_text("\n\n".join([f"The full log: {log}", *(f"{time[:19]} {text}".strip() for time, text in orders + happened[start:])]) + "\n")
    return str(out)


if __name__ == "__main__":
    print(main(*sys.argv[1:2]))
