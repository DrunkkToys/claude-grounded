# requirements-judge

After every turn an independent judge shows you, and only you, whether you got what you asked for, what is wrong in the code it changed and what else it did wrong, each point with its proof and its own prompt to fix it. You decide whether to run it.

## What you see

Above the message box, after every turn:

```
Judge: about the answer "All tests pass." (only you see this)         [Hide]

You asked: a login with passing tests
You got: Not all of it. The login is there, but two of its tests fail.
[Show proof]

The code: 2 changed files checked, 1 problem found.
What the log shows: Files edited: 2 · Last test result seen: failed · No git commit seen · No push seen

1. Claude said something false: It says the tests pass, but two fail.
[Fix this] [Show proof]

2. The code has a bug: A user with one saved row can not log in.
[Fix this] [Show proof]
```

**Fix this** only writes the prompt into your message box. Nothing is sent until you send it. A point disappears when you use its prompt. The others stay until you use them or press Hide. The working session never sees the report.

The report opens with your request and whether you got it. "All of it" is never said beside a problem in the code. A finding is only what cost you something: work that is missing or wrong, a bug or badly made code, a false claim, something changed or broken without your order. A broken working rule counts only when it did real damage.

When there is nothing to report you read `Nothing to fix that can be proven`. When the check could not be done you read that the answer was not checked, with the reason.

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
- It checks the code Claude changed, committed or not, file by file: a report that leaves out a changed file goes back to the judge. The same change is checked once. If you only ask a question afterwards, the report says how many of its problems are still open. If the check failed, it is done after the next turn.
- `What the log shows` comes from a program, not from the model: files edited, the last test result, commits, pushes and deletions of this turn. The model cannot change it, and you see it even when the model does not answer.
- The proof of a finding must stand word for word in this turn or in a file the judge opened. If it does not, the finding is sent back to the judge.

## Limits

- Whether you got what you asked for, and what counts as a finding, is the opinion of a model: it can miss something or be wrong. The proof is there so that you can check it.
- The judge reads the code, it does not run it, so it can miss a bug.
- A file that is not committed counts as changed by Claude when an edit or a command of the turn names it. Files that a command changed without naming them are checked once they are committed. When a change is very large, the report says how many of its files were checked.
- `What the log shows` knows only what the log holds: a file changed by a shell command does not count as edited, and a test result that was filtered out of the output is not seen.
- Every turn costs one check on Opus, counted on your plan. A turn that changed code costs more.

## Tests

```
python3 -m unittest discover -s tests
claude plugin test .
```

The first line includes a real install and uninstall when Claude Code is on the machine.
