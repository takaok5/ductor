# Background Tasks Directory

This directory contains folders for active and completed background tasks.
Each subfolder holds a task's metadata (TASKMEMORY.md, rule files).

**Do not manually edit or create task folders here.**

## Managing tasks

Use the tools in `$DUCTOR_HOME/workspace/tools/task_tools/`.
From Windows PowerShell, use `$env:DUCTOR_HOME\workspace\tools\task_tools\...`.

- **Create**: `python "$DUCTOR_HOME/workspace/tools/task_tools/create_task.py" --name "..." "prompt"`
- **List**: `python "$DUCTOR_HOME/workspace/tools/task_tools/list_tasks.py"`
- **Cancel**: `python "$DUCTOR_HOME/workspace/tools/task_tools/cancel_task.py" TASK_ID`
- **Resume**: `python "$DUCTOR_HOME/workspace/tools/task_tools/resume_task.py" TASK_ID "follow-up"`

See `$DUCTOR_HOME/workspace/tools/task_tools/CLAUDE/GEMINI/AGENTS.md` for full documentation.
