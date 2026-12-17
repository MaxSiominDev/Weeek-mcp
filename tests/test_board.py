"""Board task listing: the API pages, rendering of both detail levels, filters."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx2
import pytest

from conftest import UNAUTHENTICATED_BODY, client_returning, html_response, json_response
from weeek_mcp import service
from weeek_mcp.config import Config
from weeek_mcp.errors import BoardNotFound, SessionExpired, TaskNotFound, WeeekError
from weeek_mcp.files import store
from weeek_mcp.session import credentials, storage
from weeek_mcp.session.storage import StoredSession

BOARD_URL = "https://app.weeek.net/ws/424242/project/7/board/9"

BOARD = {
    "id": 9,
    "name": "Apps",
    "project_id": 7,
    "statuses": [
        {"id": 12, "name": "Backlog", "taskCount": 2, "completedTaskCount": 0},
        {"id": 6, "name": "In progress", "taskCount": 0, "completedTaskCount": 0},
        {"id": 8, "name": "Done", "taskCount": 1, "completedTaskCount": 2},
    ],
}

MEMBERS = {
    "success": True,
    "data": [
        {"id": "user-a", "firstName": "Max", "lastName": "Semin"},
        {"id": "user-b", "firstName": "Olga", "lastName": "Bajwa"},
    ],
}

PROJECTS = {"success": True, "projects": [{"id": 1, "name": "Mobile"}]}

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
DESCRIPTION_TEXT = "Full description for 247"
DESCRIPTION_IMAGE = "https://api.weeek.net/ws/424242/files/body-img-uuid"
COMMENT_IMAGE = "https://api.weeek.net/ws/424242/files/comment-img-uuid"
ATTACHMENT_LINK = "https://api.weeek.net/ws/424242/files/att-uuid"


def doc(*blocks: dict) -> dict:
    return {"version": 1, "data": {"type": "doc", "content": list(blocks)}}


def paragraph(text: str) -> dict:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def task(task_id: int, title: str, **overrides) -> dict:
    payload = {
        "id": task_id,
        "title": title,
        "completed": False,
        "priority": None,
        "type": "action",
        "assignees": [],
        "authorId": None,
        "startDateTime": None,
        "dueDateTime": None,
        "createdAt": "2026-07-29T10:00:00+00:00",
        "commentsCount": 0,
        "filesCount": 0,
    }
    payload.update(overrides)
    return payload


TASK_248 = task(248, "Build board listing")
TASK_247 = task(
    247,
    "Polish output",
    priority=2,
    type="meet",
    assignees=["user-b"],
    authorId="user-a",
    startDateTime="2026-08-01T09:00:00Z",
    dueDateTime="2026-08-10T18:00:00Z",
    commentsCount=1,
    filesCount=1,
    locations=[{"projectId": 1}],
)
TASK_227 = task(227, "Old task", completed=True)
TASK_230 = task(230, "Open task")
TASK_229 = task(229, "Another done", completed=True)

BACKLOG = [TASK_248, TASK_247]

DONE_PAGES = {
    0: ([TASK_227, TASK_230], True),
    # 227 repeats across the page boundary and must not be listed twice.
    2: ([TASK_229, TASK_227], False),
}

PAGES = {
    12: {0: (BACKLOG, False)},
    6: {0: ([], False)},
    8: DONE_PAGES,
}

ALL_TASKS = {t["id"]: t for t in [TASK_248, TASK_247, TASK_227, TASK_230, TASK_229]}

FULL_TASKS = {
    task_id: {**payload, "content": doc(), "comments": []}
    for task_id, payload in ALL_TASKS.items()
}
FULL_TASKS[247] = {
    **TASK_247,
    "content": doc(
        paragraph(DESCRIPTION_TEXT),
        {"type": "image", "attrs": {"link": DESCRIPTION_IMAGE, "name": "body-shot.png"}},
    ),
    "comments": [
        {
            "id": 1,
            "parentId": None,
            "userId": "user-b",
            "sentAt": "2026-07-29T11:00:00Z",
            "user": {"id": "user-b", "name": "Olga Bajwa", "email": "o@example.com"},
            "content": doc(
                paragraph("Please check the screenshot."),
                {"type": "image", "attrs": {"link": COMMENT_IMAGE, "name": "shot.png"}},
            ),
        }
    ],
}

FILES_BY_TASK = {
    247: [
        {
            "id": "att-uuid",
            "name": "diagram.png",
            "service": "weeek",
            "size": len(PNG),
            "downloadLink": ATTACHMENT_LINK,
            "mimeType": "image/png",
        }
    ]
}

SEEN: list[httpx2.Request] = []


def make_handler(
    board_payload: dict = BOARD,
    pages: dict = PAGES,
    members: dict | None = None,
    projects: dict | None = None,
    full_tasks: dict | None = None,
    files_by_task: dict | None = None,
):
    full_tasks = full_tasks if full_tasks is not None else FULL_TASKS
    files_by_task = files_by_task if files_by_task is not None else FILES_BY_TASK

    def handler(request: httpx2.Request) -> httpx2.Response:
        SEEN.append(request)
        path = request.url.path
        if request.method == "GET" and path == "/ws/424242/tm/boards/9":
            return json_response(board_payload)
        if request.method == "GET" and path == "/ws/424242/members":
            return json_response(members or MEMBERS)
        if request.method == "GET" and path == "/ws/424242/tm/projects":
            return json_response(projects or PROJECTS)
        if request.method == "GET" and path.startswith("/ws/424242/files/"):
            return httpx2.Response(
                200, content=PNG, headers={"content-type": "image/png"}
            )
        if request.method == "POST" and path.startswith("/ws/424242/tm/board-columns/"):
            column_id = int(path.split("/")[-2])
            body = json.loads(request.content)
            page = pages.get(column_id, {}).get(body["offset"], ([], False))
            tasks, has_more = page
            return json_response(
                {"success": True, "tasks": tasks, "hasMoreTasks": has_more}
            )
        if request.method == "GET" and path.startswith("/ws/424242/tm/tasks/"):
            tail = path.removeprefix("/ws/424242/tm/tasks/")
            if tail.endswith("/files"):
                task_id = int(tail.removesuffix("/files"))
                return json_response(
                    {"success": True, "files": files_by_task.get(task_id, [])}
                )
            task_id = int(tail)
            payload = full_tasks.get(task_id)
            if payload is None:
                payload = {
                    **task(task_id, f"Task {task_id}"),
                    "content": doc(),
                    "comments": [],
                }
            return json_response({"success": True, "task": payload})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return handler


@pytest.fixture
def config():
    return Config(
        session=StoredSession(
            cookies={"weeek_session": "abc"},
            stored_at=datetime.now(UTC),
            workspace_id=424242,
        ),
    )


@pytest.fixture(autouse=True)
def isolated_root(tmp_path, monkeypatch):
    SEEN.clear()
    monkeypatch.setattr(store, "ROOT", tmp_path / "weeek-mcp")


def sent_to(predicate) -> list[httpx2.Request]:
    return [r for r in SEEN if predicate(r)]


async def listing(config, handler=None, **kwargs) -> str:
    async with client_returning(handler or make_handler()) as client:
        return await service.list_board_tasks(BOARD_URL, config, client=client, **kwargs)


async def test_compact_listing_groups_tasks_by_column_and_marks_completed(config):
    out = await listing(config)

    assert "# Board: Apps" in out
    assert "https://app.weeek.net/ws/424242/project/7/board/9" in out
    assert "## Backlog (2)" in out
    assert "- #248 Build board listing" in out
    assert "- #247 Polish output" in out
    assert "## In progress (0)" in out
    assert "_(none)_" in out
    assert "## Done (3)" in out
    assert "- #227 Old task (completed)" in out
    assert "- #230 Open task" in out
    assert "- #229 Another done (completed)" in out
    assert out.count("#227") == 1
    assert "## Warnings" not in out


async def test_compact_listing_fetches_only_board_and_columns(config):
    await listing(config)

    assert not sent_to(lambda r: r.url.path.endswith("/members"))
    assert not sent_to(lambda r: r.url.path.endswith("/tm/projects"))
    assert not sent_to(lambda r: "/tm/tasks/" in r.url.path)


async def test_column_pages_advance_by_the_returned_batch_size(config):
    await listing(config)

    done_pages = [
        json.loads(r.content)
        for r in sent_to(lambda r: r.url.path.endswith("/board-columns/8/tasks"))
    ]
    assert done_pages == [
        {"perPage": 20, "offset": 0},
        {"perPage": 20, "offset": 2},
    ]


async def test_full_listing_returns_each_task_like_get_task(config, tmp_path):
    out = await listing(config, detail="full")

    assert "### Polish output" in out
    assert "Task 247 · https://app.weeek.net/ws/424242/task/247" in out
    assert "**Status:** open · **Priority:** High · **Type:** meet" in out
    assert "**Project:** Mobile" in out
    assert "**Assignees:** Olga Bajwa" in out
    assert "**Author:** Max Semin" in out
    assert (
        "**Dates:** starts 2026-08-01 09:00:00, due 2026-08-10 18:00:00, "
        "created 2026-07-29 10:00:00" in out
    )
    assert "#### Description" in out
    assert DESCRIPTION_TEXT in out
    body_saved = tmp_path / "weeek-mcp" / "247" / "body-shot.png"
    assert body_saved.read_bytes() == PNG
    assert f"[body-shot.png: open `{body_saved}` with Read]" in out
    assert "#### Attachments" in out
    diagram_saved = tmp_path / "weeek-mcp" / "247" / "diagram.png"
    assert diagram_saved.read_bytes() == PNG
    assert str(diagram_saved) in out
    assert "#### Comments (1)" in out
    assert "##### Olga Bajwa, 2026-07-29 11:00:00" in out
    assert "Please check the screenshot." in out
    shot_saved = tmp_path / "weeek-mcp" / "247" / "shot.png"
    assert shot_saved.read_bytes() == PNG
    assert f"`{shot_saved}`" in out
    assert "**Status:** completed" in out
    assert "user-a" not in out
    assert "user-b" not in out
    assert sent_to(lambda r: r.url.path.endswith("/members"))
    assert sent_to(lambda r: r.url.path.endswith("/tm/projects"))
    assert sent_to(lambda r: r.url.path == "/ws/424242/tm/tasks/247")
    assert sent_to(lambda r: r.url.path == "/ws/424242/tm/tasks/247/files")


@pytest.mark.parametrize("column", ["backlog", "12"])
async def test_column_filter_by_name_or_id_fetches_only_that_column(config, column):
    out = await listing(config, column=column)

    assert "## Backlog (2)" in out
    assert "## Done" not in out
    column_calls = sent_to(lambda r: "/board-columns/" in r.url.path)
    assert [r.url.path for r in column_calls] == [
        "/ws/424242/tm/board-columns/12/tasks"
    ]


async def test_column_filter_with_full_detail_fetches_only_that_columns_tasks(config):
    out = await listing(config, column="backlog", detail="full")

    assert "### Build board listing" in out
    assert "### Polish output" in out
    assert "Old task" not in out
    task_calls = [
        r.url.path
        for r in sent_to(
            lambda r: "/tm/tasks/" in r.url.path and not r.url.path.endswith("/files")
        )
    ]
    assert sorted(task_calls) == [
        "/ws/424242/tm/tasks/247",
        "/ws/424242/tm/tasks/248",
    ]


async def test_unknown_column_error_lists_available_columns(config):
    with pytest.raises(WeeekError, match="no column 'Sprint'") as exc:
        await listing(config, column="Sprint")

    assert "Backlog (12)" in str(exc.value)
    assert "Done (8)" in str(exc.value)


async def test_duplicate_column_names_require_an_id(config):
    board = {
        **BOARD,
        "statuses": [
            {"id": 1, "name": "Todo", "taskCount": 0, "completedTaskCount": 0},
            {"id": 2, "name": "todo", "taskCount": 0, "completedTaskCount": 0},
        ],
    }

    with pytest.raises(WeeekError, match="matches more than one column") as exc:
        await listing(config, handler=make_handler(board_payload=board), column="todo")

    assert "pass its id instead" in str(exc.value)
    assert not sent_to(lambda r: "/board-columns/" in r.url.path)


async def test_failed_members_lookup_degrades_to_raw_ids_in_full_detail(config):
    base = make_handler()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/424242/members":
            return html_response()
        return base(request)

    out = await listing(config, handler=handler, detail="full")

    assert "**Assignees:** user-b" in out
    assert "**Author:** user-a" in out


async def test_failed_projects_lookup_degrades_gracefully_in_full_detail(config):
    base = make_handler()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/424242/tm/projects":
            return html_response()
        return base(request)

    out = await listing(config, handler=handler, detail="full")

    assert "### Polish output" in out
    assert "**Project:**" not in out


async def test_a_task_in_two_columns_is_fetched_once_in_full_detail(config):
    board = {
        **BOARD,
        "statuses": [
            {"id": 12, "name": "Backlog", "taskCount": 1, "completedTaskCount": 0},
            {"id": 6, "name": "In progress", "taskCount": 1, "completedTaskCount": 0},
        ],
    }
    pages = {12: {0: ([TASK_248], False)}, 6: {0: ([TASK_248], False)}}

    out = await listing(
        config,
        handler=make_handler(board_payload=board, pages=pages),
        detail="full",
    )

    assert out.count("### Build board listing") == 2
    assert len(sent_to(lambda r: r.url.path == "/ws/424242/tm/tasks/248")) == 1


async def test_full_task_loading_bounds_concurrency(monkeypatch):
    in_flight = 0
    peak = 0

    async def fake(private, workspace_id, task_id):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            loop.call_soon(future.set_result, None)
            await future
            return task_id
        finally:
            in_flight -= 1

    monkeypatch.setattr(service, "_load_full_task", fake)
    task_ids = list(range(1, 11))
    results = await service._load_full_tasks(None, 424242, task_ids)

    assert results == task_ids
    assert 1 < peak <= service.FULL_TASK_CONCURRENCY


async def test_an_early_full_task_failure_stops_pending_tasks(config):
    board = {
        **BOARD,
        "statuses": [
            {"id": 12, "name": "Backlog", "taskCount": 6, "completedTaskCount": 0}
        ],
    }
    tasks = [task(i, f"Task {i}") for i in range(1, 7)]
    pages = {12: {0: (tasks, False)}}
    base = make_handler(board_payload=board, pages=pages)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/424242/tm/tasks/1":
            SEEN.append(request)
            return json_response(
                {"success": False, "code": 404, "message": "not found"}, 404
            )
        return base(request)

    with pytest.raises(TaskNotFound, match="1"):
        await listing(config, handler=handler, detail="full")

    task_calls = sent_to(
        lambda r: "/tm/tasks/" in r.url.path and not r.url.path.endswith("/files")
    )
    assert 1 <= len(task_calls) <= service.FULL_TASK_CONCURRENCY


async def test_an_expired_session_is_renewed_during_full_task_loading(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(credentials, "password_for", lambda email: "s3cret")

    stale = Config(
        session=StoredSession(
            cookies={"weeek_session": "stale"},
            stored_at=datetime.now(UTC),
            workspace_id=424242,
            email="max@example.com",
        )
    )
    attempts = {"task": 0, "logins": 0}
    base = make_handler()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/auth/login":
            attempts["logins"] += 1
            return httpx2.Response(
                200,
                content=b'{"success": true}',
                headers=[
                    ("content-type", "application/json"),
                    ("set-cookie", "weeek_session=renewed; Max-Age=7200; path=/"),
                ],
            )
        if request.url.path == "/ws/424242/tm/tasks/247":
            attempts["task"] += 1
            if attempts["task"] == 1:
                return json_response(UNAUTHENTICATED_BODY)
        return base(request)

    async with client_returning(handler) as client:
        out = await service.list_board_tasks(
            BOARD_URL, stale, client=client, column="Backlog", detail="full"
        )

    assert attempts["logins"] == 1
    assert attempts["task"] == 2
    assert DESCRIPTION_TEXT in out
    assert (tmp_path / "weeek-mcp" / "247" / "diagram.png").read_bytes() == PNG
    assert storage.load().cookies["weeek_session"] == "renewed"


async def test_a_failing_column_waits_for_sibling_requests_to_settle(config):
    sibling_done = asyncio.Event()
    board = {
        **BOARD,
        "statuses": [
            {"id": 12, "name": "Backlog", "taskCount": 1, "completedTaskCount": 0},
            {"id": 8, "name": "Done", "taskCount": 0, "completedTaskCount": 0},
        ],
    }

    async def handler(request: httpx2.Request) -> httpx2.Response:
        SEEN.append(request)
        path = request.url.path
        if path == "/ws/424242/tm/boards/9":
            return json_response(board)
        if path.endswith("/board-columns/12/tasks"):
            return json_response(UNAUTHENTICATED_BODY)
        if path.endswith("/board-columns/8/tasks"):
            await asyncio.sleep(0.02)
            sibling_done.set()
            return json_response({"success": True, "tasks": [], "hasMoreTasks": False})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with pytest.raises(SessionExpired):
        await listing(config, handler=handler)

    assert sibling_done.is_set()


async def test_a_board_count_mismatch_is_surfaced(config):
    board = {
        **BOARD,
        "statuses": [
            {"id": 12, "name": "Backlog", "taskCount": 5, "completedTaskCount": 0}
        ],
    }
    out = await listing(config, handler=make_handler(board_payload=board))

    assert "Weeek reports 5 tasks in column 'Backlog' but returned 2" in out


async def test_a_repeating_page_does_not_loop_forever(config):
    board = {
        **BOARD,
        "statuses": [
            {"id": 12, "name": "Backlog", "taskCount": 1, "completedTaskCount": 0}
        ],
    }
    pages = {
        12: {
            0: ([task(248, "Build board listing")], True),
            1: ([task(248, "Build board listing")], True),
        }
    }
    out = await listing(config, handler=make_handler(board_payload=board, pages=pages))

    assert out.count("#248") == 1
    calls = sent_to(lambda r: "/board-columns/12/tasks" in r.url.path)
    assert len(calls) == 2


async def test_a_missing_board_propagates(config):
    def handler(request: httpx2.Request) -> httpx2.Response:
        SEEN.append(request)
        return json_response({"message": "Record not found"}, 404)

    with pytest.raises(BoardNotFound, match="9"):
        await listing(config, handler=handler)


async def test_a_missing_task_detail_propagates(config):
    base = make_handler()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/424242/tm/tasks/247":
            return json_response({"success": False, "code": 404, "message": "not found"}, 404)
        return base(request)

    with pytest.raises(TaskNotFound, match="247"):
        await listing(config, handler=handler, detail="full")


async def test_task_comment_count_mismatch_is_surfaced_in_full_detail(config):
    full_tasks = {
        **FULL_TASKS,
        247: {**FULL_TASKS[247], "commentsCount": 5},
    }
    out = await listing(
        config,
        handler=make_handler(full_tasks=full_tasks),
        detail="full",
    )

    assert "#### Warnings" in out
    assert "Weeek reports 5 comments but returned 1" in out


async def test_an_unknown_detail_level_is_rejected(config):
    with pytest.raises(WeeekError, match="Unknown detail level"):
        await listing(config, detail="everything")


async def test_an_expired_session_is_renewed_for_board_listing(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(credentials, "password_for", lambda email: "s3cret")

    stale = Config(
        session=StoredSession(
            cookies={"weeek_session": "stale"},
            stored_at=datetime.now(UTC),
            workspace_id=424242,
            email="max@example.com",
        )
    )
    attempts = {"board": 0, "logins": 0}
    base = make_handler()

    def handler_with_expiry(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/auth/login":
            attempts["logins"] += 1
            return httpx2.Response(
                200,
                content=b'{"success": true}',
                headers=[
                    ("content-type", "application/json"),
                    ("set-cookie", "weeek_session=renewed; Max-Age=7200; path=/"),
                ],
            )
        if request.url.path == "/ws/424242/tm/boards/9":
            attempts["board"] += 1
            if attempts["board"] == 1:
                return json_response(UNAUTHENTICATED_BODY)
        return base(request)

    async with client_returning(handler_with_expiry) as client:
        out = await service.list_board_tasks(BOARD_URL, stale, client=client)

    assert attempts["logins"] == 1
    assert attempts["board"] == 2
    assert "## Backlog (2)" in out
    assert storage.load().cookies["weeek_session"] == "renewed"


async def test_a_reissued_cookie_during_board_listing_is_written_back(
    monkeypatch, tmp_path, config
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    base = make_handler()

    def reissuing(request: httpx2.Request) -> httpx2.Response:
        response = base(request)
        if request.url.path == "/ws/424242/tm/boards/9":
            return httpx2.Response(
                200,
                content=response.content,
                headers=[
                    ("content-type", "application/json"),
                    ("set-cookie", "weeek_session=reissued; Max-Age=7200; path=/"),
                ],
            )
        return response

    out = await listing(config, handler=reissuing)

    assert "## Backlog (2)" in out
    assert storage.load().cookies["weeek_session"] == "reissued"
