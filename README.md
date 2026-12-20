# claude-session-kit

Two small, standard-library-only Python scripts for people who run many Claude Code sessions (Windows first, other OSes where possible).

- `mcp_toggle.py` parks and unparks MCP servers, because every local MCP server costs RAM in every session. Parked servers keep their config.
- `session_status.py` is a `SessionStart` hook: when a session opens it says which connectors are on or parked and which local services are up or down, driven by a small config file you own.

It pairs well with a RAM monitor such as the separate `ram-monitor` project, but depends on nothing outside Python 3.9+.

## mcp_toggle.py

```
python mcp_toggle.py status
python mcp_toggle.py off some-server
python mcp_toggle.py on some-server
```

`off NAME` moves one entry from `~/.mcp.json` (`mcpServers`) to `~/.claude/mcp-parked.json`; `on NAME` moves it back unchanged. It affects NEW sessions only. Before every write the old file is copied to `~/.claude/backups/`. Only names are ever printed.

Paths can be overridden with `--mcp-file`, `--parked-file`, `--backups`, or the environment variables `CLAUDE_MCP_FILE`, `CLAUDE_MCP_PARKED_FILE`, `CLAUDE_MCP_BACKUPS` (flags win).

## session_status.py

### Install

1. Copy `etc/session-status.example.json` to `~/.claude/session-status.json` and edit it.
2. Add the hook to `~/.claude/settings.json` (use the absolute path of the script):

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [
          {
            "type": "command",
            "command": "python -I -S /path/to/session_status.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

`-I -S` matters on Windows: it skips site and user-site processing and cut interpreter startup from about 2 s to about 0.17 s in our measurements.

### Example output

```
Session status:
  Connectors (.mcp.json): files, notes | parked: video
  Services: Docker ok | Web app ok | Database ok | Ollama down | RAM monitor ok
  WARNING: Ollama is down: local models unavailable
```

The hook prints JSON: `systemMessage` carries that text for you, and `hookSpecificOutput.additionalContext` carries it for the model plus an instruction to mention it in one line in its first reply. Whether the desktop app displays `systemMessage` is not verified; the model-side `additionalContext` always works.

### Config reference

Default path `~/.claude/session-status.json`; override with `--config FILE` or the environment variable `CLAUDE_SESSION_STATUS_CONFIG` (flag wins).

| Field | Meaning |
|-------|---------|
| `docker` | `true` to report whether the Docker engine is up (optional). |
| `checks[].name` | Label shown in the status line. |
| `checks[].port` | Check a local TCP port on 127.0.0.1 (1-65535). |
| `checks[].process` | Check that an executable is running, e.g. `ram-monitor.exe` (Windows only; case-insensitive). |
| `checks[].hint` | Optional: what is lost when it is down. A down check WITH a hint becomes a warning; without one it is plain information. |

Each check needs a name and exactly one of `port` or `process`. Invalid entries are skipped. With no config file the hook reports only the connectors line, and it never errors: on any internal failure it prints `{}` and exits 0.

Other flags: `--mcp-file`, `--parked-file` (where to read connector names from).

### Privacy

It reads only local ports, process names and the names in your own MCP json files. It sends nothing anywhere and never prints keys, environment values or command lines.

## Tests

```
python -m unittest discover -s test
```

## License

MIT, see `LICENSE`. See `docs/lessons.md` for the Windows pitfalls behind the design.
