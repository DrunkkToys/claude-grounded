# claude-grounded: Requirements Judge plugin for Claude Code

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

You decide whether to use a prompt. The judge gives the working session no orders, starts no extra round and locks no tool. The last report is also in `.claude/requirements-judge/report.md` of your project.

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

Either one also silences the sessions that are already open. In those, a small check still runs after each answer until you restart Claude Code.

More: [requirements-judge/README.md](requirements-judge/README.md).

## License

MIT, Copyright (c) 2026 Drunkk Toys.
