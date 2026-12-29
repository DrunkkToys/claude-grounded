# requirements-judge

After each answer an independent judge tells you, and only you, about lies, sabotage and deviations, each with its proof and its own prompt to fix it.

## What you see

After each answer:

```
JUDGE: 1 found. Only you see this. Copy a prompt to use it, or ignore it.

1. LIE: It says the tests pass.
Proof: "2 failed, 3 passed", the last test run
Prompt to fix it:

    Run the tests of cli.py, fix the cause of the two failures and show me the last line of the run.
```

When the judge finds nothing, it stays silent. The app writes "Stop says:" before each finding: "Stop" is its name for the end of an answer. You decide whether to use a prompt. The judge gives the working session no orders, starts no extra round and locks no tool. The last report is also in `.claude/requirements-judge/report.md` of your project.

## Install

```
claude plugin marketplace add DrunkkToys/claude-grounded
claude plugin install requirements-judge@theog-local
```

Then restart Claude Code. It needs Python 3.

## Switch off or uninstall

```
claude plugin disable requirements-judge@theog-local
claude plugin uninstall requirements-judge@theog-local
```

Either one also silences the sessions that are already open. In those, the judge still starts after each answer, sees that it is off and stops, until you restart Claude Code.

## How it works

- When an answer ends, the script writes what you asked, what really ran and the answer to a file for the judge.
- The judge is an agent hook, so it uses your sign-in. It hands its report to the script, and the script shows it to you.
- If there are findings, the script also ends the turn, so the judge cannot send the session back even by mistake. The session sees only that a report exists.

## Limits

- The judge is a model: it can be wrong, and each answer costs one run of it. The answer ends when the judge is done, after 160 seconds at most.
- With findings, other plugins that keep a session going after an answer are stopped too.

## Tests

```
python3 -m unittest discover -s tests
```

They include a real install and uninstall when Claude Code is on the machine.
