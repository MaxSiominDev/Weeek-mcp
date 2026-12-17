"""Lay a board's task list out as Markdown for a model to read."""

from __future__ import annotations

from .task import is_truthy


def render(
    board: dict,
    *,
    workspace_id: int,
    columns: list[tuple[dict, list[dict]]],
    detail: str,
    full_tasks: dict[int, str] | None = None,
    warnings: list[str] | None = None,
) -> str:
    parts = [_header(board, workspace_id)]

    for status, tasks in columns:
        parts.append(_column(status, tasks, detail, full_tasks or {}))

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
    status: dict,
    tasks: list[dict],
    detail: str,
    full_tasks: dict[int, str],
) -> str:
    name = status.get("name") or f"Column {status.get('id')}"
    heading = f"## {name} ({len(tasks)})"
    if not tasks:
        return f"{heading}\n\n_(none)_"
    if detail == "full":
        body = "\n\n".join(full_tasks[task.get("id")].strip() for task in tasks)
    else:
        body = "\n".join(_compact_task(task) for task in tasks)
    return f"{heading}\n\n{body}"


def _compact_task(task: dict) -> str:
    line = f"- #{task.get('id')} {task.get('title') or '(untitled)'}"
    if is_truthy(task.get("completed")):
        line += " (completed)"
    return line
