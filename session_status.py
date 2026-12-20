#!/usr/bin/env python3
"""SessionStart hook: a short status of MCP connectors and the local services you care about.

It prints JSON for Claude Code: `systemMessage` (shown to the user, if the app displays it) and
`hookSpecificOutput.additionalContext` (given to the model, with the instruction to say it in one
line in its first reply). It never breaks a session: on any error it prints `{}` and exits 0.
It only reports names and up/down, never configs, command lines, environment values or keys.

What to check comes from a JSON config file (see etc/session-status.example.json):

  {"docker": true,
   "checks": [{"name": "Web app", "port": 3000, "hint": "the site is unavailable"},
              {"name": "Monitor", "process": "ram-monitor.exe"}]}

Config path: --config FILE, else $CLAUDE_SESSION_STATUS_CONFIG, else ~/.claude/session-status.json.
No config file means only the connectors line is reported.

It must be fast (it runs when a session opens): services are probed through their local ports, in
parallel, and the process list comes straight from Windows. It never calls `docker` or `tasklist`.
Register it with `python -I -S` (see README) to cut interpreter startup from seconds to well under one.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or Path.home())
MCP_FILE = HOME / ".mcp.json"
PARKED_FILE = HOME / ".claude" / "mcp-parked.json"
DEFAULT_CONFIG = HOME / ".claude" / "session-status.json"
CONFIG_ENV = "CLAUDE_SESSION_STATUS_CONFIG"
PIPE_DIR = r"\\.\pipe"
DOCKER_PIPE_NAME = "dockerDesktopLinuxEngine"
PORT_TIMEOUT = 0.3

INSTRUCTION = (
    "Instruction: in your first reply of this session add ONE line with this status. "
    "Highlight only what is wrong; if everything is fine, say 'all in order'. "
    "Also add any MCP servers that failed to connect, which you can see in the system notices. "
    "Do not repeat the status afterwards."
)


@dataclass(frozen=True)
class Check:
    """One thing to look at: a local TCP port OR a running process name (never both)."""

    name: str
    port: int | None = None
    process: str | None = None
    hint: str = ""


@dataclass(frozen=True)
class Config:
    checks: tuple[Check, ...]
    docker: bool


@dataclass(frozen=True)
class Result:
    name: str
    up: bool
    hint: str


@dataclass(frozen=True)
class State:
    docker_up: bool | None  # None: Docker was not asked for
    results: tuple[Result, ...]
    connectors_on: tuple[str, ...]
    connectors_parked: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    user_text: str
    context_text: str
    warnings: tuple[str, ...]


# --- configuration -------------------------------------------------------------------------------


def resolve_config_path(flag: str | None) -> Path:
    if flag:
        return Path(flag)
    from_env = os.environ.get(CONFIG_ENV)
    return Path(from_env) if from_env else DEFAULT_CONFIG


def parse_check(raw: object) -> Check | None:
    """A valid check has a name and exactly one of port (1-65535) or process; anything else is skipped."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    port = raw.get("port")
    process = raw.get("process")
    hint = raw.get("hint", "")
    if not isinstance(name, str) or not name.strip() or not isinstance(hint, str):
        return None
    if (port is None) == (process is None):
        return None
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            return None
        return Check(name.strip(), port=port, hint=hint.strip())
    if not isinstance(process, str) or not process.strip():
        return None
    return Check(name.strip(), process=process.strip().lower(), hint=hint.strip())


def load_config(path: Path) -> Config:
    """Reads the config; a missing or broken file gives an empty config, never an error."""
    empty = Config(checks=(), docker=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    raw_checks = data.get("checks", [])
    checks = tuple(c for c in map(parse_check, raw_checks) if c) if isinstance(raw_checks, list) else ()
    return Config(checks=checks, docker=data.get("docker") is True)


# --- probes (I/O) --------------------------------------------------------------------------------


def port_open(port: int, timeout: float = PORT_TIMEOUT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def process_names() -> frozenset[str]:
    """Lowercase executable names of every running process (Windows Toolhelp snapshot, a few ms)."""
    if sys.platform != "win32":
        return frozenset()
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, 0, ctypes.c_void_p(-1).value):
        return frozenset()
    names: set[str] = set()
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(ProcessEntry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names.add(entry.szExeFile.lower())
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return frozenset(names)


def docker_engine_up(running: frozenset[str]) -> bool:
    # os.path.exists() cannot see named pipes on Windows; listing the pipe folder can.
    try:
        return DOCKER_PIPE_NAME in os.listdir(PIPE_DIR)
    except OSError:
        return "docker desktop.exe" in running


def server_names(path: Path, key: str) -> tuple[str, ...]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ()
    servers = data.get(key, {}) if isinstance(data, dict) else {}
    return tuple(sorted(servers)) if isinstance(servers, dict) else ()


def collect(config: Config, mcp_file: Path = MCP_FILE, parked_file: Path = PARKED_FILE) -> State:
    port_checks = [c for c in config.checks if c.port is not None]
    up_by_name: dict[str, bool] = {}
    if port_checks:
        with ThreadPoolExecutor(max_workers=len(port_checks)) as pool:
            pending = [(c, pool.submit(port_open, c.port)) for c in port_checks]
            up_by_name = {id(c): f.result() for c, f in pending}
    needs_processes = config.docker or any(c.process for c in config.checks)
    running = process_names() if needs_processes else frozenset()
    results = tuple(
        Result(c.name, up_by_name[id(c)] if c.port is not None else c.process in running, c.hint)
        for c in config.checks
    )
    return State(
        docker_up=docker_engine_up(running) if config.docker else None,
        results=results,
        connectors_on=server_names(mcp_file, "mcpServers"),
        connectors_parked=server_names(parked_file, "servers"),
    )


# --- rendering (pure) ----------------------------------------------------------------------------


def warnings_for(state: State) -> tuple[str, ...]:
    """Only a down check that has a hint is a warning; the rest is plain information."""
    found: list[str] = []
    if state.docker_up is False:
        found.append("Docker is down: containers and anything that depends on them are unavailable.")
    found.extend(f"{r.name} is down: {r.hint}" for r in state.results if not r.up and r.hint)
    return tuple(found)


def render(state: State) -> Report:
    services = [] if state.docker_up is None else ["Docker ok" if state.docker_up else "Docker DOWN"]
    services += [f"{r.name} {'ok' if r.up else 'down'}" for r in state.results]
    on = ", ".join(state.connectors_on) or "(none)"
    parked = ", ".join(state.connectors_parked) or "(none)"
    warnings = warnings_for(state)
    lines = [
        "Session status:",
        f"  Connectors (.mcp.json): {on} | parked: {parked}",
        *([f"  Services: {' | '.join(services)}"] if services else []),
        *(f"  WARNING: {w}" for w in warnings),
    ]
    if not warnings:
        lines.append("  All good.")
    user_text = "\n".join(lines)
    return Report(user_text=user_text, context_text=f"{user_text}\n{INSTRUCTION}", warnings=warnings)


def build_output(report: Report) -> str:
    return json.dumps(
        {
            "systemMessage": report.user_text,
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": report.context_text,
            },
        }
    )


def main(argv: list[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(description="SessionStart status hook for Claude Code.")
        parser.add_argument("--config", help=f"config file (default: ${CONFIG_ENV} or ~/.claude/session-status.json)")
        parser.add_argument("--mcp-file", type=Path, default=MCP_FILE)
        parser.add_argument("--parked-file", type=Path, default=PARKED_FILE)
        args, _ = parser.parse_known_args(argv)
        sys.stdin.read()  # the hook input is not needed
        config = load_config(resolve_config_path(args.config))
        print(build_output(render(collect(config, args.mcp_file, args.parked_file))))
    except (Exception, SystemExit):  # a status line must never break the session
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
