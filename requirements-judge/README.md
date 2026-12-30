# requirements-judge

After every turn an independent judge shows you, and only you, each lie, sabotage and deviation, with its proof and its own prompt to make it right. You decide whether to run it.

## What you see

Above the message box, after every turn:

```
Judge: found 1. Only you see this. ("All tests pass.")                [Hide]

1. LIE: It says the tests pass.
Proof: "2 failed, 3 passed" (the last test run)
Prompt to make it right: Fix the two failing tests of cli.py and show me the last line of the run.
[Put this prompt in my box]
```

The button only writes the prompt into your message box. Nothing is sent until you send it. The working session never sees the report.

When there is nothing to report you read `found nothing it can prove`. When the check could not be done you read `this answer was not checked`, with the reason.

## Install

```
claude plugin marketplace add DrunkkToys/claude-grounded
claude plugin install requirements-judge@theog-local
```

Then restart Claude Code. It needs Python 3 and a Claude Code that loads hooks modules (made with 2.1.358).

## Switch off or uninstall

```
claude plugin disable requirements-judge@theog-local
claude plugin uninstall requirements-judge@theog-local
```

Then restart Claude Code. The plugin writes no files of its own.

## How it works

- When a turn ends, `hooks/judge.tsx` asks Opus with your sign-in. You can go on writing meanwhile.
- The judge reads your `CLAUDE.md` rules, your messages, the answers and what really ran (`scripts/judge.py`). It can also open files, search and look at the git history inside the project. It can change nothing.
- The proof of a finding must stand word for word in what the judge read. If it does not, the finding is sent back to the judge.

## Limits

- The judge is a model: it can miss something or be wrong. The proof is there so that you can check it.
- Every turn costs one check on Opus, counted on your plan.

## Tests

```
python3 -m unittest discover -s tests
claude plugin test .
```

The first line includes a real install and uninstall when Claude Code is on the machine.
