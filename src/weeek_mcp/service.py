"""Read one task with its comments and files, or list the tasks on a board."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

import httpx2

from .config import Config
from .errors import SessionExpired, WeeekError
from .files import store
from .files.download import Downloaded, fetch_attachments, fetch_comment_images
from .render.board import render as render_board
from .render.task import Names, render
from .session import auth, browser, credentials, storage
from .session.client import SessionApi
from .session.prosemirror import ImageRef, body_of, collect_images
from .session.storage import StoredSession
from .url import BoardRef, TaskRef, parse_board_ref, parse_task_ref

TIMEOUT = 30.0
FULL_TASK_CONCURRENCY = 5


@dataclass
class _TaskContent:
    task: dict
    comments: list[dict]
    attachments: list[Downloaded]
    comment_images: dict[str, Downloaded]
    warnings: list[str]


@dataclass
class _BoardSnapshot:
    board: dict
    names: Names
    columns: list[tuple[dict, list[dict]]]
    warnings: list[str]
    full_tasks: dict[int, _TaskContent] = field(default_factory=dict)


async def get_task(
    raw_url: str, config: Config, *, client: httpx2.AsyncClient | None = None
) -> str:
    ref = parse_task_ref(raw_url)
    session = config.require_session()

    store.sweep()

    async with AsyncExitStack() as stack:
        if client is None:
            client = await stack.enter_async_context(
                httpx2.AsyncClient(timeout=TIMEOUT, follow_redirects=True)
            )

        async def read(private: SessionApi) -> tuple[tuple[dict, Names, list[dict]], int]:
            task, names, files, workspace_id = await _read(private, ref, session)
            return (task, names, files), workspace_id

        (task, names, files), workspace_id, private = await _run_with_renewal(
            session, client, read
        )
        content = await _collect_task_content(private, ref.task_id, task, files)
        _persist_refreshed(private, session, workspace_id)

    return render(
        content.task,
        url=_permalink(workspace_id, ref.task_id),
        names=names,
        comments=content.comments,
        attachments=content.attachments,
        comment_images=content.comment_images,
        warnings=content.warnings,
    )


async def list_board_tasks(
    raw_url: str,
    config: Config,
    *,
    column: str | None = None,
    detail: str = "compact",
    client: httpx2.AsyncClient | None = None,
) -> str:
    if detail not in ("compact", "full"):
        raise WeeekError(f"Unknown detail level {detail!r}. Use 'compact' or 'full'.")

    ref = parse_board_ref(raw_url)
    session = config.require_session()
    if detail == "full":
        store.sweep()

    async with AsyncExitStack() as stack:
        if client is None:
            client = await stack.enter_async_context(
                httpx2.AsyncClient(timeout=TIMEOUT, follow_redirects=True)
            )

        async def read(private: SessionApi) -> tuple[_BoardSnapshot, int]:
            snapshot = await _read_board(private, ref, column, detail)
            return snapshot, ref.workspace_id

        snapshot, workspace_id, private = await _run_with_renewal(session, client, read)
        _persist_refreshed(private, session, workspace_id)

    full_tasks = {
        task_id: render(
            content.task,
            url=_permalink(workspace_id, task_id),
            names=snapshot.names,
            comments=content.comments,
            attachments=content.attachments,
            comment_images=content.comment_images,
            warnings=content.warnings,
            heading_level=3,
        )
        for task_id, content in snapshot.full_tasks.items()
    }

    return render_board(
        snapshot.board,
        workspace_id=workspace_id,
        columns=snapshot.columns,
        detail=detail,
        full_tasks=full_tasks,
        warnings=snapshot.warnings,
    )


async def _run_with_renewal[T](
    session: StoredSession,
    client: httpx2.AsyncClient,
    action: Callable[[SessionApi], Awaitable[tuple[T, int]]],
) -> tuple[T, int, SessionApi]:
    private = SessionApi(session.cookies, client)
    try:
        result, workspace_id = await action(private)
    except SessionExpired:
        fresh = await _renew(session, client)
        private = SessionApi(fresh, client)
        try:
            result, workspace_id = await action(private)
        except SessionExpired:
            raise _renewal_failed(session) from None
        # Persist only once the fresh jar has proven itself.
        storage.save(
            fresh,
            workspace_id=workspace_id,
            email=session.email,
            browser=session.browser,
        )
    return result, workspace_id, private


def _persist_refreshed(
    private: SessionApi, session: StoredSession, workspace_id: int
) -> None:
    # Keep a mid-request reissue, unless the session came from WEEEK_COOKIE.
    if private.refreshed and not session.ephemeral:
        storage.save(
            private.cookies,
            workspace_id=workspace_id,
            email=session.email,
            browser=session.browser,
        )


async def _read(
    private: SessionApi, ref: TaskRef, session: StoredSession
) -> tuple[dict, Names, list[dict], int]:
    workspace_id = await _workspace_id(ref.workspace_id or session.workspace_id, private)
    # return_exceptions: all three settle even when one fails.
    task, names, files = _first_error_or(
        await asyncio.gather(
            private.task_with_comments(workspace_id, ref.task_id),
            _lookups(private, workspace_id),
            private.task_files(workspace_id, ref.task_id),
            return_exceptions=True,
        )
    )
    return task, names, files, workspace_id


async def _read_board(
    private: SessionApi, ref: BoardRef, column: str | None, detail: str
) -> _BoardSnapshot:
    board, members, projects = await _board_lookups(private, ref, detail)
    statuses = [
        status
        for status in board.get("statuses") or []
        if isinstance(status, dict) and status.get("id") is not None
    ]
    selected = _select_columns(statuses, column)
    fetched = _first_error_or(
        await asyncio.gather(
            *(_column_tasks(private, ref.workspace_id, status["id"]) for status in selected),
            return_exceptions=True,
        )
    )

    columns: list[tuple[dict, list[dict]]] = []
    warnings: list[str] = []
    for status, tasks in zip(selected, fetched, strict=True):
        columns.append((status, tasks))
        _warn_on_count_mismatch(status, tasks, warnings)

    full_tasks: dict[int, _TaskContent] = {}
    if detail == "full":
        task_ids = list(
            dict.fromkeys(task["id"] for _, tasks in columns for task in tasks)
        )
        contents = await _load_full_tasks(private, ref.workspace_id, task_ids)
        full_tasks = dict(zip(task_ids, contents, strict=True))

    names = _names(members, projects)
    return _BoardSnapshot(
        board=board,
        names=names,
        columns=columns,
        warnings=warnings,
        full_tasks=full_tasks,
    )


async def _board_lookups(
    private: SessionApi, ref: BoardRef, detail: str
) -> tuple[dict, list, list]:
    requests = [private.board(ref.workspace_id, ref.board_id)]
    if detail == "full":
        requests.append(private.members(ref.workspace_id))
        requests.append(private.projects(ref.workspace_id))
    outcomes = await asyncio.gather(*requests, return_exceptions=True)

    board = outcomes[0]
    if isinstance(board, BaseException):
        raise board

    if detail != "full":
        return board, [], []
    members = outcomes[1]
    projects = outcomes[2]
    return (
        board,
        members if isinstance(members, list) else [],
        projects if isinstance(projects, list) else [],
    )


async def _load_full_tasks(
    private: SessionApi, workspace_id: int, task_ids: list[int]
) -> list[_TaskContent]:
    if not task_ids:
        return []

    results: list = [None] * len(task_ids)
    failures: list[tuple[int, Exception]] = []
    pending = iter(enumerate(task_ids))

    async def worker() -> None:
        while not failures:
            try:
                index, task_id = next(pending)
            except StopIteration:
                return
            try:
                results[index] = await _load_full_task(private, workspace_id, task_id)
            except Exception as exc:  # noqa: BLE001
                failures.append((index, exc))
                return

    workers = min(FULL_TASK_CONCURRENCY, len(task_ids))
    await asyncio.gather(*(worker() for _ in range(workers)))
    if failures:
        _, exc = min(failures, key=lambda failure: failure[0])
        raise exc
    return results


async def _load_full_task(
    private: SessionApi, workspace_id: int, task_id: int
) -> _TaskContent:
    task, files = _first_error_or(
        await asyncio.gather(
            private.task_with_comments(workspace_id, task_id),
            private.task_files(workspace_id, task_id),
            return_exceptions=True,
        )
    )
    return await _collect_task_content(private, task_id, task, files)


async def _collect_task_content(
    private: SessionApi, task_id: int, task: dict, files: list[dict]
) -> _TaskContent:
    comments = [c for c in task.get("comments") or [] if isinstance(c, dict)]

    warnings: list[str] = []
    expected = task.get("commentsCount")
    if isinstance(expected, int) and expected != len(comments):
        warnings.append(
            f"Weeek reports {expected} comments but returned {len(comments)}. "
            "Some may be missing from this response."
        )

    directory = store.task_dir(task_id)
    images: list[ImageRef] = collect_images([body_of(task)])
    images += collect_images([body_of(c) for c in comments])
    attachments, comment_images = await asyncio.gather(
        fetch_attachments(private, files, directory),
        fetch_comment_images(private, images, directory),
    )
    return _TaskContent(
        task=task,
        comments=comments,
        attachments=attachments,
        comment_images=comment_images,
        warnings=warnings,
    )


def _select_columns(statuses: list[dict], column: str | None) -> list[dict]:
    if column is None or not column.strip():
        return statuses

    query = column.strip()
    for status in statuses:
        if str(status["id"]) == query:
            return [status]

    matches = [
        status
        for status in statuses
        if str(status.get("name") or "").strip().casefold() == query.casefold()
    ]
    if len(matches) == 1:
        return matches

    available = ", ".join(f"{s.get('name')} ({s['id']})" for s in statuses) or "none"
    if len(matches) > 1:
        raise WeeekError(
            f"Column {query!r} matches more than one column on this board; pass its "
            f"id instead. Available columns: {available}."
        )
    raise WeeekError(f"Board has no column {query!r}. Available columns: {available}.")


async def _column_tasks(
    private: SessionApi, workspace_id: int, column_id: int
) -> list[dict]:
    tasks: list[dict] = []
    seen: set = set()
    offset = 0
    while True:
        body = await private.column_tasks(workspace_id, column_id, offset=offset)
        batch = [
            task
            for task in body.get("tasks") or []
            if isinstance(task, dict) and task.get("id") is not None
        ]
        fresh = [task for task in batch if task["id"] not in seen]
        seen.update(task["id"] for task in fresh)
        tasks.extend(fresh)
        if not body.get("hasMoreTasks") or not batch or not fresh:
            break
        offset += len(batch)
    return tasks


def _warn_on_count_mismatch(status: dict, tasks: list[dict], warnings: list[str]) -> None:
    task_count = status.get("taskCount")
    completed_count = status.get("completedTaskCount")
    if not (isinstance(task_count, int) and isinstance(completed_count, int)):
        return
    expected = task_count + completed_count
    if expected != len(tasks):
        name = status.get("name") or status["id"]
        warnings.append(
            f"Weeek reports {expected} tasks in column {name!r} but returned "
            f"{len(tasks)}. Some may be missing from this response."
        )


def _people_names(members: list) -> dict[str, str]:
    people: dict[str, str] = {}
    for member in members:
        if isinstance(member, dict) and member.get("id"):
            label = " ".join(
                filter(None, [member.get("firstName"), member.get("lastName")])
            ).strip()
            people[str(member["id"])] = label or str(member.get("email") or member["id"])
    return people


def _first_error_or(results: list):
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return results


async def _lookups(private: SessionApi, workspace_id: int) -> Names:
    # Cosmetic: raw ids beat failing the whole read.
    members, projects = await asyncio.gather(
        private.members(workspace_id), private.projects(workspace_id), return_exceptions=True
    )
    return _names(members, projects)


def _names(members: object, projects: object) -> Names:
    names = Names()
    if isinstance(members, list):
        names.people = _people_names(members)
    if isinstance(projects, list):
        for project in projects:
            if isinstance(project, dict) and project.get("id") is not None:
                names.projects[int(project["id"])] = str(project.get("name") or project["id"])
    return names


async def _workspace_id(known: int | None, private: SessionApi) -> int:
    if known:
        return known
    workspaces = await private.workspaces()
    if workspaces:
        try:
            return int(workspaces[0]["id"])
        except (KeyError, TypeError, ValueError):
            pass
    raise WeeekError(
        "Could not determine which workspace this task belongs to. Paste the "
        "full task link from the browser, it carries the workspace id, "
        "rather than a bare task number."
    )


async def _renew(session: StoredSession, client: httpx2.AsyncClient) -> dict[str, str]:
    if session.email is not None:
        return await _renew_by_password(session, client)
    if session.browser is not None:
        # Keychain and file reads can block on a dialog.
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(browser.extract, session.browser), timeout=30
            )
        except TimeoutError:
            raise WeeekError(
                f"Reading the Weeek session from {session.browser} timed out, a "
                "keychain prompt may be waiting for you. Approve it (choose "
                "'Always Allow'), or run `weeek-mcp login --from-browser` in a terminal."
            ) from None
    raise SessionExpired() from None


async def _renew_by_password(session: StoredSession, client: httpx2.AsyncClient) -> dict[str, str]:
    password = credentials.password_for(session.email or "")
    if not password:
        raise WeeekError(
            f"The Weeek session has expired and no password is stored for "
            f"{session.email} to renew it with. Run `weeek-mcp login` again."
        )
    return await auth.login(session.email or "", password, client)


def _renewal_failed(session: StoredSession) -> WeeekError:
    if session.browser:
        return WeeekError(
            f"The Weeek session has expired and the cookie in {session.browser} is "
            f"no longer valid either. Open app.weeek.net in {session.browser}, log "
            "in, then try again."
        )
    return SessionExpired()


def _permalink(workspace_id: int, task_id: int) -> str:
    return f"https://app.weeek.net/ws/{workspace_id}/task/{task_id}"
