# claude-grounded: Requirements Judge plugin for Claude Code

`requirements-judge` is a Claude Code plugin that catches Claude claiming passing tests, a commit or a push that did not happen. It sends Claude back once to do the work. If the claim is false again, the session ends and you get a card for a new one with only your task.

No model runs in its hooks. A review by a model is a command you type, and it only reports to you.

How it works, limits and tests: [requirements-judge/README.md](requirements-judge/README.md).

## Install

```
/plugin marketplace add DrunkkToys/claude-grounded
/plugin install requirements-judge@theog-local
```

Restart Claude Code after installing or updating. It needs Python 3.

## License

MIT, Copyright (c) 2026 Drunkk Toys.
