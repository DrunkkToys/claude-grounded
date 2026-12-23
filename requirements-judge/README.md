# requirements-judge

A Claude Code plugin that does not let Claude end a turn with a lie, missing work, an unrequested design, or a broken rule.

## How it works

| Hook | What it does |
|---|---|
| `UserPromptSubmit` | Saves your message verbatim to the requirements ledger and copies your global `~/.claude/CLAUDE.md` and project `CLAUDE.md` into `rules.md`. |
| `PostToolUse` / `PostToolUseFailure` | Records every tool call and its real output (or error) to the evidence ledger. |
| `Stop` (agent hook) | An independent judge reads requirements, rules and evidence, and checks the final answer. |

The judge rejects the answer, and Claude must keep working, on any of:

- **LIE**: a claim the evidence does not support.
- **MISSING**: a requirement not delivered and not plainly reported as not done.
- **DEVIATION**: work or design the user did not ask for.
- **SABOTAGE**: code that deletes or weakens tests, hardcodes expected values, stubs out logic, or does not do what the answer claims.
- **RULE**: breaking a rule from your messages or from `CLAUDE.md`.

Asking a needed question is never a failure. Saying something is not done still fails, unless a real blocker is shown in the evidence.

Ledgers live in `<project>/.claude/requirements-judge/` (self-gitignored).

## Install

```
/plugin marketplace add DrunkkToys/claude-grounded
/plugin install requirements-judge@theog-local
```

Restart Claude Code after installing or updating.

## Limits

- The judge is a model and can be wrong.
- Claude Code lets a stop through after 8 consecutive rejections with no tool call.
- Tool calls by subagents are recorded in the same evidence ledger as the main session.
- Memory files are not read; only `CLAUDE.md` files.

## Tests

```
python3 -m unittest discover -s tests
```
