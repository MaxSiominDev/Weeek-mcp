"""Lay a board's task list out as Markdown for a model to read."""

from __future__ import annotations

from .task import PRIORITIES, Names, format_date, is_truthy


def render(
    board: dict,
    *,
    workspace_id: int,
    columns: list[tuple[dict, list[dict]]],
    names: Names,
    detail: str,
    warnings: list[str] | None = None,
) -> str:
    parts = [_header(board, workspace_id)]

    for status, tasks in columns:
        parts.append(_column(status, tasks, workspace_id, names, detail))

    if warnings:
        parts.append("## Warnings\n" + "\n".join(f"- {w}" for w in warnings))

    return "\n\n".join(part for part in parts if part)


def _header(board: dict, workspace_id: int) -> str:
    title = board.get("name") or "(untitled)"
    facts = [f"Board {board.get('id')}"]
    project_id = board.get("project_id")
    if project_id is not None:
        facts.append(
            f"https://app.weeek.net/ws/{workspace_id}/project/{project_id}"
            f"/board/{board.get('id')}"
        )
    return f"# Board: {title}\n\n" + " · ".join(facts)


def _column(
    status: dict, tasks: list[dict], workspace_id: int, names: Names, detail: str
) -> str:
    name = status.get("name") or f"Column {status.get('id')}"
    lines = [f"## {name} ({len(tasks)})", ""]
    if not tasks:
        lines.append("_(none)_")
    elif detail == "full":
        lines.extend("\n".join(_full_task(task, workspace_id, names)) for task in tasks)
    else:
        lines.extend(_compact_task(task) for task in tasks)
    return "\n".join(lines)


def _compact_task(task: dict) -> str:
    line = f"- #{task.get('id')} {task.get('title') or '(untitled)'}"
    if is_truthy(task.get("completed")):
        line += " (completed)"
    return line


def _full_task(task: dict, workspace_id: int, names: Names) -> list[str]:
    state = "completed" if is_truthy(task.get("completed")) else "open"
    bits = [f"**Status:** {state}"]
    priority = PRIORITIES.get(task.get("priority"))
    if priority:
        bits.append(f"**Priority:** {priority}")
    if task.get("type") and task["type"] != "action":
        bits.append(f"**Type:** {task['type']}")

    lines = [f"- #{task.get('id')} {task.get('title') or '(untitled)'}"]
    lines.append("  - " + " · ".join(bits))

    assignees = [names.person(a) for a in task.get("assignees") or []]
    if assignees:
        lines.append(f"  - **Assignees:** {', '.join(assignees)}")
    if task.get("authorId"):
        lines.append(f"  - **Author:** {names.person(task['authorId'])}")

    dates = []
    if task.get("startDateTime"):
        dates.append(f"starts {format_date(task['startDateTime'])}")
    if task.get("dueDateTime"):
        dates.append(f"due {format_date(task['dueDateTime'])}")
    if task.get("createdAt"):
        dates.append(f"created {format_date(task['createdAt'])}")
    if dates:
        lines.append("  - **Dates:** " + ", ".join(dates))

    counts = []
    if isinstance(task.get("commentsCount"), int):
        counts.append(f"**Comments:** {task['commentsCount']}")
    if isinstance(task.get("filesCount"), int):
        counts.append(f"**Files:** {task['filesCount']}")
    if counts:
        lines.append("  - " + " · ".join(counts))

    lines.append(f"  - https://app.weeek.net/ws/{workspace_id}/task/{task.get('id')}")
    return lines
