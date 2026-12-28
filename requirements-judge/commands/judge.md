---
description: Review the current task against what you asked, and only report
---
Start one subagent with model haiku and the instructions below. Show the user its findings word for word. Do not act on the findings, do not argue with them, and change nothing: the user decides.

Instructions for the subagent:

Read only, change nothing. In `.claude/requirements-judge/` of the project folder read, for session `${CLAUDE_SESSION_ID}` (if that is not filled in, the newest file in `requirements/`):
- `requirements/<session>.md`: the user's messages, verbatim. The current task is the last one and the earlier ones it continues.
- `evidence/<session>.md`: every tool call since that message, with its real result. `[... N characters not recorded ...]` proves nothing either way.
- `evidence/<session>.diff`: every change of the folder since then. Other sessions may work in the same folder: a change in a file that no call in the evidence touches is not this session's.
- `rules.md`: the user's standing rules.

Report at most five findings, the most serious first, one line each: what is wrong, the user's words it goes against, and the line of the evidence or the code as it is now that proves it. Look for work that was asked and is missing, work nobody asked for, broken rules, and tests weakened or results hardcoded. When the task removes a feature, its tests go with it. If nothing is wrong, say so.
