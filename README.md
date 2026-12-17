# weeek-mcp

A read-only MCP server for [Weeek](https://weeek.net).

Give your AI assistant a task link, and it can read the entire task, including its description, comments and screenshots. No need to download attachments and upload them to the chat yourself.

## Features

- Read tasks from Weeek links or task IDs.
- Read comments and download attachments, including images posted in comments.
- List board tasks by column, including completed tasks.
- Automatically renew expired sessions.

The server is intentionally limited to reading tasks and boards. It doesn't modify anything in Weeek.

## Installation

Requires Python 3.14. Using [uv](https://docs.astral.sh/uv/getting-started/installation/) is recommended:

```bash
uv tool install 'weeek-mcp[browser] @ git+https://github.com/MaxSiominDev/weeek-mcp'
```

Add the server to your MCP client's configuration:

```json
{
  "mcpServers": {
    "weeek": {
      "command": "weeek-mcp"
    }
  }
}
```

## Authentication

If you're already logged into Weeek in Chrome, run:

```bash
weeek-mcp login --from-browser
weeek-mcp doctor
```

This also works with Google and SSO accounts. You may need to grant access to your OS keychain.

Other login options:

```bash
weeek-mcp login --from-browser arc  # Another browser
weeek-mcp login                    # Email and password
weeek-mcp login --cookie           # Manual session cookie
weeek-mcp logout                   # Clear saved credentials
```

Weeek sessions expire after about two hours. Browser and password-based login support automatic renewal.

For manual cookie login, copy the full `Cookie` request header from a request to `api.weeek.net` in your browser's Network tab. Include the `remember_app_*` cookie for automatic session renewal.

Passwords are stored in the OS keychain. Session cookies are stored locally in `~/.config/weeek-mcp/session` with restricted permissions.

## Tools

### `weeek_get_task`

Accepts a task link or ID and returns the task details, comments and attachment paths.

Comments are required. If they cannot be retrieved, the call fails.

Attachments are downloaded to `/tmp/weeek-mcp/{task_id}/` rather than embedded in the response.

### `weeek_list_board_tasks`

Accepts a board link and returns its tasks grouped by column.

Optional parameters:

- `column`: filter by column name or ID.
- `detail="full"`: fetch each task's full content like `weeek_get_task`, including description, comments and downloaded file paths. Can be slow on a whole board, so use `column` when you only need one column.

## Limitations

The server uses Weeek's undocumented internal API, which may change without notice. Authentication requires a browser session rather than an API token.

## License

MIT. See [NOTICE](NOTICE) for third-party attribution.