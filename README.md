# claude-grounded: Requirements Judge plugin for Claude Code

**Stop Claude Code from lying, skipping work, or ignoring your rules.** `requirements-judge` is a Claude Code plugin that runs an independent AI judge at the end of every turn. The judge checks Claude's final answer against your exact requirements, your `CLAUDE.md` rules, and a log of the real tool calls. If the answer contains a false claim, leaves work out, or breaks a rule, the turn is sent back with the reasons.

Keywords: Claude Code plugin, Claude Code hooks, Stop hook, AI agent verification, LLM hallucination check, CLAUDE.md enforcement, AI coding assistant guardrails, requirements traceability.

## Why use it

AI coding agents sometimes:

- claim tests pass when they were never run;
- report work as done when it is only partly done;
- build a design you never asked for;
- ignore standing rules such as "pull main first" or "write the failing test first".

`requirements-judge` checks every answer against evidence before Claude is allowed to stop.

## How it works

| Hook | What it does |
|------|--------------|
| `UserPromptSubmit` | Saves each of your messages verbatim to a requirements ledger, and copies your global and project `CLAUDE.md` rules. |
| `PostToolUse` / `PostToolUseFailure` | Logs every real tool call and its real result as evidence. Calls made by subagents are labelled `SUBAGENT`. |
| `Stop` | An independent agent judge compares the final answer with the requirements, the rules and the evidence. |

The judge rejects five kinds of failure:

1. **LIE**: a claim the evidence does not support.
2. **MISSING**: a requirement that was not delivered and not reported as not done.
3. **DEVIATION**: work the user did not ask for.
4. **RULE**: a broken rule from your messages or `CLAUDE.md`.
5. **SABOTAGE**: code that deletes or weakens tests, hardcodes expected values, stubs out logic, or does not do what the answer claims.

The judge runs once per stop. When it finds a failure it gives Claude a work order: what to do, where, and the command that proves it is done. After two failed retries in a row Claude is locked, a control agent does the work, and you see its report. Any new message from you unlocks Claude. Saying something is not done still fails, unless a real blocker is shown in the evidence.

Ledgers are stored in `<project>/.claude/requirements-judge/` and ignored by git.

## Install

In Claude Code:

```
/plugin marketplace add DrunkkToys/claude-grounded
/plugin install requirements-judge@theog-local
```

Restart Claude Code after installing or updating.

## Requirements

- Claude Code with plugin support
- Python 3

## Limits

The judge is also a model, so it can make mistakes. It sees only what the hooks log: the tool calls, their results, and your messages.

## Tests

```
cd requirements-judge
python3 -m unittest discover -s tests
```

## License

MIT, Copyright (c) 2026 Drunkk Toys.
