#!/usr/bin/env python3
"""mcp_toggle - park and unpark rarely used MCP servers, by hand.

The servers live in ~/.mcp.json ("mcpServers"). `off NAME` moves one entry to a parking file
(~/.claude/mcp-parked.json); `on NAME` moves it back, unchanged. Only names are ever printed,
because a server config may contain keys. It affects NEW sessions: sessions that are already
open keep what they loaded.

  python mcp_toggle.py status
  python mcp_toggle.py off some-server
  python mcp_toggle.py on some-server

Paths default to ~/.mcp.json, ~/.claude/mcp-parked.json and ~/.claude/backups. Override them with the
flags --mcp-file / --parked-file / --backups or the environment variables CLAUDE_MCP_FILE,
CLAUDE_MCP_PARKED_FILE and CLAUDE_MCP_BACKUPS (flags win).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or Path.home())
DEFAULT_MCP = HOME / ".mcp.json"
DEFAULT_PARKED = HOME / ".claude" / "mcp-parked.json"
DEFAULT_BACKUPS = HOME / ".claude" / "backups"


def env_path(variable: str, fallback: Path) -> Path:
    value = os.environ.get(variable)
    return Path(value) if value else fallback


def load(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path: Path, data: dict, backups: Path) -> None:
    """Writes JSON with LF line endings, atomically, after copying the old file to `backups`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        (backups / f"{path.name}.{stamp}.bak").write_bytes(path.read_bytes())
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def names(servers: dict) -> str:
    return ", ".join(sorted(servers)) or "(none)"


def status(mcp_path: Path, parked_path: Path) -> str:
    active = load(mcp_path, {}).get("mcpServers", {})
    parked = load(parked_path, {}).get("servers", {})
    return f"Active: {names(active)}\nParked: {names(parked)}"


def turn_off(name: str, mcp_path: Path, parked_path: Path, backups: Path) -> tuple[int, str]:
    mcp = load(mcp_path, {})
    servers = mcp.get("mcpServers", {})
    parked = load(parked_path, {"servers": {}})
    if name not in servers:
        where = "is already parked" if name in parked.get("servers", {}) else "does not exist in the MCP file"
        return 1, f"'{name}' {where}."
    parked.setdefault("servers", {})[name] = servers.pop(name)
    # Save the parking file first: if the second write fails, the server is parked, not lost.
    save(parked_path, parked, backups)
    save(mcp_path, mcp, backups)
    return 0, f"'{name}' parked. NEW sessions will no longer load it; open sessions keep what they loaded."


def turn_on(name: str, mcp_path: Path, parked_path: Path, backups: Path) -> tuple[int, str]:
    mcp = load(mcp_path, {})
    parked = load(parked_path, {"servers": {}})
    if name in mcp.get("mcpServers", {}):
        return 1, f"'{name}' is already active."
    if name not in parked.get("servers", {}):
        return 1, f"'{name}' is not among the parked servers."
    mcp.setdefault("mcpServers", {})[name] = parked["servers"].pop(name)
    save(mcp_path, mcp, backups)
    save(parked_path, parked, backups)
    return 0, f"'{name}' restored. It loads in NEW sessions (Claude Code may ask for approval the first time)."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Park and unpark MCP servers by hand.")
    parser.add_argument("action", choices=["status", "off", "on"])
    parser.add_argument("name", nargs="?")
    parser.add_argument("--mcp-file", type=Path, default=env_path("CLAUDE_MCP_FILE", DEFAULT_MCP))
    parser.add_argument("--parked-file", type=Path, default=env_path("CLAUDE_MCP_PARKED_FILE", DEFAULT_PARKED))
    parser.add_argument("--backups", type=Path, default=env_path("CLAUDE_MCP_BACKUPS", DEFAULT_BACKUPS))
    args = parser.parse_args(argv)

    if args.action == "status":
        print(status(args.mcp_file, args.parked_file))
        return 0
    if not args.name:
        parser.error(f"'{args.action}' needs a server name")
    action = turn_off if args.action == "off" else turn_on
    code, message = action(args.name, args.mcp_file, args.parked_file, args.backups)
    print(message)
    return code


if __name__ == "__main__":
    sys.exit(main())
