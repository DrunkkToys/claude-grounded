# requirements-judge

A Claude Code plugin that catches Claude claiming passing tests, a commit or a push that did not happen.

## How it works

Every hook is the same small script. No model runs in a hook, so a wrong opinion can never send Claude back.

| Hook | What it does |
|---|---|
| `UserPromptSubmit` | Saves your message word for word and copies your global and project `CLAUDE.md`. |
| `PostToolUse` / `PostToolUseFailure` | Records every tool call with its real result, subagents included, and the code diff. |
| `Stop` | Compares what the answer claims with what ran. |
| `PreToolUse` | Holds a session that is over to one call: the card for the new session. |

Only three claims are checked, because only these can be disproved without an opinion: the tests pass, it is committed, it is pushed.

1. The first false claim sends Claude back once, to do the work.
2. If a claim is false again, the session is over. It may only put up a card for a new session, which you start with one click. The new session gets your latest message, the false claims, and where to find your rules, the diff and the history.
3. If the new session does the same, it is stopped and you are told. Nothing starts again by itself.

Any message from you opens everything again.

## Review by a model

`/requirements-judge:judge` starts one Haiku subagent that compares the task with what was done and shows you what it found: missing work, work nobody asked for, broken rules, weakened tests. It runs only when you type it, and Claude is told not to act on it.

## Install

```
/plugin marketplace add DrunkkToys/claude-grounded
/plugin install requirements-judge@theog-local
```

Restart Claude Code after installing or updating.

## Limits

- Claims are found by their words, so an unusual wording is missed and an odd one can be misread. A misreading costs at most two extra rounds.
- Missing work is not found automatically: use the review command.
- The new session needs the Claude desktop app. Elsewhere the session is stopped and you are told.
- Sessions that share a folder share the diff.

Records are kept in `<project>/.claude/requirements-judge/` and ignored by git.

## Tests

```
python3 -m unittest discover -s tests
```
