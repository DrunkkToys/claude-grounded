#!/usr/bin/env python3
"""judge.py TRANSCRIPT: prints as JSON what the judge reads (the user's rules, the session, the changed code) and the
facts of its log."""
import hashlib, json, os, re, subprocess, sys
from datetime import datetime
from pathlib import Path

SIZE = 60000  # characters of the session; the user's older messages come on top
CODE = 120000  # characters of the changed code
ONE_FILE = 40000  # characters of the changes of one file
THIS_TURN = "=== THE TURN TO JUDGE ==="
NOT_THE_USER = ("<system-reminder", "<command-", "<local-command", "<task-notification", "<agent-message",
                "<side-sessions-event", "<ci-monitor-event", "Another Claude session", "Caveat:",
                "[Request interrupted", "[SYSTEM NOTIFICATION")
GIT = r"(?:^|[;&|({])\s*(?:\w+=\S*\s+)*git(?:\s+-[Cc]\s+\S+|\s+--?\S+)*\s+"
# How a test run ends: unittest, pytest, bun and claude, node, jest and vitest, cargo, go.
VERDICT = (r"Ran \d+ tests? in \S+\s+(?:OK|FAILED \(.*\))|^(?:FAILED \(.*\)|=*\s*\d+ (?:passed|failed|errors?)\b.* in [\d.]+s.*"
           r"|\s*\d+ fail|# fail \d+|\s*Tests:?\s.*\d+ (?:passed|failed).*|test result: (?:ok|FAILED).*"
           r"|(?:ok|FAIL)\s+\S+\s+[\d.]+s.*)$")
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
BAD = r"[1-9]\d* (?:failed|errors?|fail$)|FAIL|# fail [1-9]"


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


def calls(rows):
    """(time, name, input, failed, result) of every tool call that ended."""
    asked = {}
    for row in rows:
        for b in blocks(row):
            if b.get("type") == "tool_use":
                asked[b["id"]] = b
            elif b.get("type") == "tool_result" and b["tool_use_id"] in asked:
                call, said = asked.pop(b["tool_use_id"]), b.get("content") or ""
                yield (row.get("timestamp", ""), call["name"], call["input"], bool(b.get("is_error")),
                       said if isinstance(said, str) else plain(said))


def events(rows, who=""):
    """[(time, text)]: what the user wrote, what Claude said, and every tool call with its result."""
    out = [(time, f"DID {who}{name} {cut(json.dumps(args, ensure_ascii=False), 1500)}\n"
                  f"RESULT{' (FAILED)' if failed else ''}: {cut(result, 1500)}")
           for time, name, args, failed, result in calls(rows)]
    for row in rows:
        time = row.get("timestamp", "")
        if not who and user_text(row):
            out.append((time, f"USER {cut(user_text(row), 6000)}"))
        if not who and row["type"] == "assistant" and plain(blocks(row)):
            out.append((time, f"SAID {plain(blocks(row))}"))
    return out


def agents(log):
    return [load(path) for path in (log.with_suffix("") / "subagents").glob("*.jsonl")]


def beginnings(rows):
    """When each turn began. Only a row that starts a turn says who sent it: the user, or the app when an agent or a
    command reports back."""
    return sorted(row["timestamp"] for row in rows if row["type"] == "user" and row.get("origin"))


def beginning(rows):
    return max(beginnings(rows), default="")


def work(log, rows):
    """Every tool call of the session and its subagents, in the order they ended."""
    return sorted((call for part in [rows, *agents(log)] for call in calls(part)), key=lambda call: call[0])


def bare(command):
    """A shell command without the texts in it, which only look like commands."""
    command = re.sub(r"<<-?\s*(['\"]?)(\w+)\1.*?\n\s*\2\b", "", command, flags=re.S)
    return re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "TEXT", command)


def commits(command):
    return bool(re.search(GIT + r"commit\b", bare(command), re.M))


def tests(result):
    """How the test runs in this output ended, or "" when there is none."""
    ends = {bool(re.search(BAD, end)) for end in re.findall(VERDICT, result, re.M)}
    return {(): "", (False,): "passed", (True,): "failed"}.get(tuple(ends), "both passes and failures")


def refs(command, result):
    """(pushed, deleted): the branches and tags the server took, as git push prints them."""
    moved = r"\[new \w+\]|[0-9a-f]{7,}\.{2,3}[0-9a-f]{7,}"
    if "\nTo " in f"\n{result}" or not re.search(GIT + r"push\b", command, re.M):
        result = "".join(re.findall(r"^To \S+\n((?:[ ].*(?:\n|$))+)", result, re.M))
    elif re.search(GIT + r"(?:fetch|pull)\b", command, re.M):
        moved = r"\[new \w+\]"  # a fetch prints moved branches the same way
    return (re.findall(rf"^\s*[+*]?\s*(?:{moved})\s+\S+\s+-> (?!origin/)(\S+)", result, re.M),
            re.findall(r"^\s*- \[deleted\]\s+(?!\(none\))(\S+)", result, re.M))


def facts(log):
    """What the log proves about the last turn without a model."""
    rows = load(log)
    began = beginning(rows)
    done = [call for call in work(log, rows) if call[0] >= began]
    edits = [(time, args.get("file_path") or args.get("notebook_path")) for time, name, args, failed, _ in done
             if name in EDITS and not failed]
    shell = [(time, bare(args.get("command", "")), failed, result) for time, name, args, failed, result in done
             if name == "Bash"]

    def count(pattern):
        return sum(len(re.findall(pattern, command, re.M)) for _, command, failed, _ in shell if not failed)

    def times(n):
        return f"{n} time{'s' * (n > 1)}"

    files = {path for _, path in edits}
    outside = sum(not Path(path).is_relative_to(Path.cwd()) for path in files)
    runs = [(time, tests(result)) for time, _, _, result in shell if tests(result)]
    taken = [refs(command, result) for _, command, _, result in shell]
    pushed, deleted = ([ref for refs in part for ref in refs] for part in ([p for p, _ in taken], [d for _, d in taken]))
    committed, pushes = count(GIT + r"commit\b"), count(GIT + r"push\b")
    removals = count(r"(?:^|[;&|({])\s*(?:git\s+)?rm\s")
    unseen = pushes - len(pushed) - len(deleted)

    out = [f"Files edited: {len(files)}" + (f" ({outside} outside this project)" if outside else "") if files
           else "No file edit seen"]
    if runs:
        late = ", files were edited after it" if edits and edits[-1][0] > runs[-1][0] else ""
        out.append(f"Last test result seen: {runs[-1][1]}{late}")
    else:
        out.append("No test result seen")
    out.append(f"git commit ran: {times(committed)}" if committed else "No git commit seen")
    if pushed:
        missing = f", {unseen} push result{'s' * (unseen > 1)} not seen" if unseen > 0 else ""
        out.append(f"Pushed: {', '.join(dict.fromkeys(pushed))}{missing}")
    elif not deleted:
        out.append(f"git push ran: {times(pushes)}, result not seen" if pushes else "No push seen")
    if deleted:
        out.append(f"Deleted on the server: {', '.join(dict.fromkeys(deleted))}")
    if removals:
        out.append(f"Delete command (rm) ran: {times(removals)}")
    return out


def git(folder, *args):
    """What git prints, or "" where there is no repository."""
    done = subprocess.run(["git", "-C", str(folder), "-c", "core.quotePath=false", *args], capture_output=True, text=True,
                          errors="replace", env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return done.stdout


def root_of(path):
    """The repository of a file or folder, or None."""
    folder = next(p for p in [path, *path.parents] if p.is_dir())
    top = git(folder, "rev-parse", "--show-toplevel").strip()
    return Path(top) if top else None


def patch_of(turn, began):
    """What the calls of a turn changed, as git shows it: [(file, patch)]. In a repository several sessions may work at
    once, so a file that is not committed counts only when a call names it and it was written since."""
    here = Path(os.path.realpath(Path.cwd()))
    how = ("--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/")
    edited = {Path(os.path.realpath(args.get("file_path") or args.get("notebook_path"))) for _, name, args, failed, _ in turn
              if name in EDITS and not failed}
    shell = [args.get("command", "") for _, name, args, _, _ in turn if name == "Bash"]
    committed = any(map(commits, shell))
    since = datetime.fromisoformat(began.replace("Z", "+00:00")).timestamp()

    def changed(path):
        named = path in edited or any(path.name in command for command in shell)
        return named and (not path.exists() or path.stat().st_mtime >= since)

    folders = {here, *edited}
    if committed:
        named = (Path(os.path.realpath(os.path.expanduser(p))) for command in shell
                 for p in re.findall(r"(?:\bcd|-C)\s+['\"]?([^\s'\";&|]+)", command))
        folders |= {path for path in named if path.is_dir()}
    out = []
    for root in sorted({root for root in map(root_of, folders) if root}):
        text = git(root, "log", "-p", "--reverse", "--no-merges", "--format=commit %h %s", f"--since={int(since)}", *how,
                   "HEAD", "--branches") if committed else ""
        kept = [name for name in git(root, "diff", "HEAD", "--name-only", "-z").split("\0") if name and changed(root / name)]
        if kept:
            text += git(root, "diff", "HEAD", *how, "--", *kept)
        for name in git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"):
            if name and changed(root / name):
                text += git(root, "diff", "--no-index", *how, "--", "/dev/null", name)
        for piece in re.split(r"^(?=diff --git |commit [0-9a-f]+ )", text, flags=re.M):
            if name := re.match(r"diff --git a/.+? b/(.+)", piece):
                path = root / name[1]
                out.append((str(path.relative_to(here) if path.is_relative_to(here) else path), piece))
    if not root_of(here):
        for path in sorted(path for path in edited if path.is_relative_to(here) and path.is_file()):
            name = str(path.relative_to(here))
            if not root_of(path):
                out.append((name, git(here, "diff", "--no-index", *how, "--", "/dev/null", name)))
    return out


def changes(log):
    """The code of the last turn that changed any: {ids, files, left, text}, or None. A code that was checked under one
    of its `ids` needs no second check: one is its turn, the other its changed lines, which a commit does not alter.
    `left` are the changed files that did not fit."""
    rows = load(log)
    began, done = beginnings(rows), work(log, rows)
    for start, end in reversed(list(zip(began, [*began[1:], "~"]))):
        turn = [call for call in done if start <= call[0] < end]
        worked = any(name in EDITS or commits(args.get("command", "")) for _, name, args, _, _ in turn)
        if (worked or turn and end == "~") and (patch := patch_of(turn, start)):
            break
    else:
        return None
    lines = sorted({line for _, piece in patch for line in re.findall(r"^(?:\+(?!\+\+ )|-(?!-- )).*", piece, re.M)})
    parts, size, fits = [], 0, {}
    for name, piece in patch:
        piece = cut(piece, ONE_FILE)
        fits[name] = fits.get(name, True) and size + len(piece) <= CODE
        if fits[name]:
            parts.append(piece)
            size += len(piece)
    return {"ids": [start, hashlib.sha256("\n".join(lines).encode()).hexdigest()],
            "files": [name for name, fit in fits.items() if fit], "left": [name for name, fit in fits.items() if not fit],
            "text": "\n".join(parts)}


def timeline(log):
    """(what stands before the last turn, the last turn)"""
    rows = load(log)
    happened = events(rows)
    for agent in agents(log):
        happened += events(agent, "(subagent) ")
    happened.sort(key=lambda event: event[0])
    began = beginning(rows)
    turn = sum(time < began for time, _ in happened)
    start, size = len(happened), 0
    while start and size + len(happened[start - 1][1]) < SIZE:
        start -= 1
        size += len(happened[start][1])
    parts = [f"{time[:19]} {cut(text, 400)}" for time, text in happened[:start] if text.startswith("USER")][-40:]
    if start:
        parts.append(f"[{start} entries up to here: only the user's messages are shown]")
    mark = len(parts)
    if turn < start:  # a long turn: every step of it, the older ones in short
        parts += [THIS_TURN, *(f"{time[:19]} {cut(text, 300)}" for time, text in happened[turn:start])]
    for i, (time, text) in enumerate(happened[start:], start):
        if i == turn:
            mark = len(parts)
            parts.append(THIS_TURN)
        parts.append(f"{time[:19]} {text}")
    if turn == len(happened):  # it only answered, and the answer comes apart from the log
        mark = len(parts)
        parts.append(THIS_TURN)
    return "\n\n".join(parts[:mark]), "\n\n".join(parts[mark:])


def rules():
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    files = [f for f in (home / "CLAUDE.md", Path("CLAUDE.md").resolve()) if f.is_file()]
    return "\n\n".join(f"# {f}\n{f.read_text(errors='replace')}" for f in files)


if __name__ == "__main__":
    log = Path(sys.argv[1])
    if log.is_file():  # sessions opened before an update still call this with the name of an event
        earlier, turn = timeline(log)
        print(json.dumps({"earlier": f"THE USER'S STANDING RULES\n\n{rules()}\n\nTHE SESSION\n\n{earlier}",
                          "turn": turn, "facts": facts(log), "code": changes(log)}))
