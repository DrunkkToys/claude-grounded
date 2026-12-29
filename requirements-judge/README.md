# requirements-judge

`/judge` reads your last working session and tells you each lie, sabotage and deviation in it, with its proof and its own prompt to fix it.

## Use

Open a new session in the same project and type:

```
/requirements-judge:judge
```

The judge writes to you in that new session:

> **1. LIE: It says the tests pass.**
>
> Proof: 10:14:02, the last test run: "2 failed, 3 passed".
>
> Prompt to fix it:
>
> ```text
> Run the tests of cli.py, fix the cause of the two failures and show me the last line of the run.
> ```

You decide whether to paste a prompt into the working session. That session never sees the report.

To judge an older session, add its id: `/requirements-judge:judge 542ea148`.

## Install

```
claude plugin marketplace add DrunkkToys/claude-grounded
claude plugin install requirements-judge@theog-local
```

Then open a new session. It needs Python 3.

## Uninstall

```
claude plugin uninstall requirements-judge@theog-local
```

The plugin has no hooks: nothing runs until you type the command, and nothing is left running after you uninstall it.

## Limits

- The judge is a model: it can miss something or be wrong. That is why every finding comes with its proof.
- It runs on Opus, whatever model the session uses: in our trials Haiku missed what Opus found.
- It reads the newest 40000 characters of a session and your older messages. For more it has to open the full log.
- The file it reads stays in your temporary folder until the system clears it.

## Tests

```
python3 -m unittest discover -s tests
```

They include a real install and uninstall when Claude Code is on the machine. They do not test how well the judge judges.
