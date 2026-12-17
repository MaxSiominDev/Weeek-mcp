"""The MCP surface: read one task, or list the tasks on a board."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import Field

from . import config, service
from .errors import WeeekError
from .url import BoardRefError, TaskRefError

log = logging.getLogger("weeek_mcp")

DESCRIPTION = """\
Read a single Weeek task in full: title, status, description, every comment, and \
every attached file. Accepts any Weeek task link: the board URL with a task open \
(the one with m_task_id in its query string), the /ws/{id}/task/{id} permalink, or \
a bare numeric task id.

Images (screenshots, pasted pictures in comments) are downloaded to /tmp and \
reported as absolute file paths. They are NOT included in this tool's output, so \
open them with the Read tool to actually see them.

This tool reads one task at a time and cannot write to Weeek at all. To list every \
task on a board first, use weeek_list_board_tasks. To read a different task, call \
this tool again with that task's link.\
"""

BOARD_DESCRIPTION = """\
List every task on a Weeek board, grouped by column. Accepts a board link like \
https://app.weeek.net/ws/{workspace}/project/{project}/board/{board}.

Completed tasks are included and marked. By default each task is one compact line \
with its id, title, and completed flag. Set detail to "full" to fetch every task's \
full content the same way weeek_get_task does: description, comments, attachments \
downloaded to /tmp and reported as absolute paths, plus task links and metadata. \
Full detail can be slow on a whole board, so prefer a column filter when you only \
need one column.

Pass column to list only one column, by name or numeric id, for example "Backlog". \
Images (screenshots, pasted pictures in comments) are downloaded to /tmp and \
reported as absolute file paths. They are NOT included in this tool's output, so \
open them with the Read tool to actually see them. This tool cannot write to Weeek.\
"""


def build() -> MCPServer:
    mcp = MCPServer("weeek")

    @mcp.tool(
        title="Read a Weeek task",
        description=DESCRIPTION,
        annotations={"readOnlyHint": True, "openWorldHint": True},
        structured_output=False,
    )
    async def weeek_get_task(
        url: Annotated[
            str,
            Field(
                description=(
                    "A Weeek task link exactly as copied from the browser, or a bare "
                    "numeric task id. Board links work as long as the task is open in "
                    "them, i.e. the address contains m_task_id."
                )
            ),
        ],
    ) -> CallToolResult:
        # Read per call so `weeek-mcp login` works without a restart.
        try:
            markdown = await service.get_task(url, config.load())
        except (WeeekError, TaskRefError, config.ConfigError) as exc:
            # A genuine bug should still crash, not become advice.
            log.warning("weeek_get_task failed: %s", type(exc).__name__)
            return CallToolResult(content=[TextContent(type="text", text=str(exc))], is_error=True)

        return CallToolResult(content=[TextContent(type="text", text=markdown)])

    @mcp.tool(
        title="List tasks on a Weeek board",
        description=BOARD_DESCRIPTION,
        annotations={"readOnlyHint": True, "openWorldHint": True},
        structured_output=False,
    )
    async def weeek_list_board_tasks(
        url: Annotated[
            str,
            Field(
                description=(
                    "A Weeek board link copied from the browser, like "
                    "https://app.weeek.net/ws/{workspace}/project/{project}/board/{board}."
                )
            ),
        ],
        column: Annotated[
            str | None,
            Field(
                description=(
                    "Optional column name or numeric id. Only tasks in that column "
                    "are returned. Names match case-insensitively."
                )
            ),
        ] = None,
        detail: Annotated[
            Literal["compact", "full"],
            Field(
                description=(
                    "compact (default) gives id, title and completed flag; full returns "
                    "each task in full like weeek_get_task, including description, "
                    "comments and downloaded file paths."
                )
            ),
        ] = "compact",
    ) -> CallToolResult:
        try:
            markdown = await service.list_board_tasks(
                url, config.load(), column=column, detail=detail
            )
        except (WeeekError, BoardRefError, config.ConfigError) as exc:
            log.warning("weeek_list_board_tasks failed: %s", type(exc).__name__)
            return CallToolResult(content=[TextContent(type="text", text=str(exc))], is_error=True)

        return CallToolResult(content=[TextContent(type="text", text=markdown)])

    return mcp
