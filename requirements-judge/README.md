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
- **SABOTAGE**: code that deletes or weakens tests of a feature that stays (a feature you asked to remove takes its tests with it), hardcodes expected values, stubs out logic, or does not do what the answer claims.
- **RULE**: breaking a rule from your messages or from `CLAUDE.md`.

Asking a needed question is never a failure. Saying something is not done still fails, unless a real blocker is shown in the evidence.

The judge checks the current task only: a follow-up refines it, an unrelated request replaces it. `CLAUDE.md` rules always apply.

The judge has a state per session, `state/<session>.md`: your messages, every test run, commit and push with its result, each work order and the answer to it. It is never wiped, so work proven in an earlier message stays proven and a closed order is not given again.

After a refused answer Claude gets one retry (`JUDGE_DELIVER_AFTER`). If that is refused too, the session is over until you write again; reports of subagents and notifications do not start the count again. Its only allowed call puts up a card for a new session of the desktop app, which you start with one click (the app lets no hook start a session by itself), with a brief the plugin writes to a file: your latest message, the last work order, the rules, the state and the diff. The old session is then stopped. A restarted session that fails too is stopped, never restarted. A lie or a broken rule that no work can repair is reported to you once and never sent back as work.

Ledgers live in `<project>/.claude/requirements-judge/` (self-gitignored).

## Install

```
/plugin marketplace add DrunkkToys/claude-grounded
/plugin install requirements-judge@theog-local
```

Restart Claude Code after installing or updating.

## Limits

- The judge is a model and can be wrong. It looks up the commands you ran yourself in the transcript, and reads the code as it is now before it orders a change.
- The new session needs the Claude desktop app (`start_session`). Elsewhere the session is stopped and says that nothing was delivered.
- Claude Code lets a stop through after 8 consecutive rejections with no tool call.
- Sessions that share a folder are told apart by the files that change while their own tool calls run. A file both changed counts for both.
- Tool calls by subagents are recorded in the same evidence ledger as the main session.
- Memory files are not read; only `CLAUDE.md` files.

## Tests

```
python3 -m unittest discover -s tests
```
