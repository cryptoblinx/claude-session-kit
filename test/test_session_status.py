"""Tests for session_status.py (run: python -m unittest discover -s test)."""
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "session_status", Path(__file__).resolve().parents[1] / "session_status.py"
)
session_status = importlib.util.module_from_spec(SPEC)
sys.modules["session_status"] = session_status  # dataclasses look the module up by name
SPEC.loader.exec_module(session_status)

Check = session_status.Check
Config = session_status.Config
Result = session_status.Result
State = session_status.State

HEALTHY = State(
    docker_up=True,
    results=(
        Result("Web app", True, ""),
        Result("Database", True, ""),
        Result("Ollama", True, "semantic search needs it"),
    ),
    connectors_on=("files", "notes"),
    connectors_parked=("video",),
)


class RenderTest(unittest.TestCase):
    def test_everything_fine_says_so_and_has_no_warnings(self):
        report = session_status.render(HEALTHY)
        self.assertEqual(report.warnings, ())
        self.assertIn("All good", report.user_text)
        self.assertIn("files, notes", report.user_text)
        self.assertIn("parked: video", report.user_text)
        self.assertIn("Docker ok", report.user_text)
        self.assertIn("Web app ok", report.user_text)

    def test_down_check_with_hint_is_a_warning_that_carries_the_hint(self):
        state = replace(HEALTHY, results=(Result("Ollama", False, "semantic search needs it"),))
        report = session_status.render(state)
        self.assertEqual(report.warnings, ("Ollama is down: semantic search needs it",))
        self.assertIn("Ollama down", report.user_text)
        self.assertNotIn("All good", report.user_text)

    def test_down_check_without_hint_is_information_not_a_warning(self):
        state = replace(HEALTHY, results=(Result("Monitor", False, ""),))
        report = session_status.render(state)
        self.assertEqual(report.warnings, ())
        self.assertIn("Monitor down", report.user_text)
        self.assertIn("All good", report.user_text)

    def test_docker_down_is_one_warning(self):
        report = session_status.render(replace(HEALTHY, docker_up=False))
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("Docker is down", report.warnings[0])
        self.assertIn("Docker DOWN", report.user_text)

    def test_docker_not_requested_is_not_mentioned(self):
        report = session_status.render(replace(HEALTHY, docker_up=None))
        self.assertNotIn("Docker", report.user_text)
        self.assertEqual(report.warnings, ())

    def test_no_checks_reports_only_connectors(self):
        state = State(docker_up=None, results=(), connectors_on=("files",), connectors_parked=())
        report = session_status.render(state)
        self.assertIn("files", report.user_text)
        self.assertNotIn("Services", report.user_text)
        self.assertEqual(report.warnings, ())

    def test_output_is_valid_ascii_json_with_both_channels(self):
        raw = session_status.build_output(session_status.render(HEALTHY))
        raw.encode("ascii")
        data = json.loads(raw)
        self.assertIn("Session status", data["systemMessage"])
        out = data["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SessionStart")
        self.assertIn("first reply", out["additionalContext"])


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data) -> Path:
        path = self.root / "cfg.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path

    def test_missing_file_gives_empty_config(self):
        config = session_status.load_config(self.root / "nope.json")
        self.assertEqual(config, Config(checks=(), docker=False))

    def test_invalid_json_gives_empty_config(self):
        self.assertEqual(session_status.load_config(self.write("{not json")), Config((), False))

    def test_wrong_top_level_type_gives_empty_config(self):
        self.assertEqual(session_status.load_config(self.write([1, 2])), Config((), False))

    def test_reads_port_and_process_checks_hint_and_docker(self):
        path = self.write(
            {
                "docker": True,
                "checks": [
                    {"name": "Web", "port": 3000},
                    {"name": "Mon", "process": "Mon.EXE", "hint": "no graphs"},
                ],
            }
        )
        config = session_status.load_config(path)
        self.assertTrue(config.docker)
        self.assertEqual(
            config.checks,
            (Check("Web", port=3000), Check("Mon", process="mon.exe", hint="no graphs")),
        )

    def test_bad_entries_are_skipped_not_fatal(self):
        path = self.write(
            {
                "checks": [
                    "text",
                    {"port": 80},  # no name
                    {"name": "both", "port": 80, "process": "x.exe"},  # ambiguous
                    {"name": "neither"},
                    {"name": "badport", "port": 70000},
                    {"name": "strport", "port": "80"},
                    {"name": "ok", "port": 8080},
                ]
            }
        )
        self.assertEqual(session_status.load_config(path).checks, (Check("ok", port=8080),))

    def test_resolve_config_path_priority_flag_then_env_then_default(self):
        with mock.patch.dict(os.environ, {"CLAUDE_SESSION_STATUS_CONFIG": "from-env.json"}):
            self.assertEqual(session_status.resolve_config_path("flag.json"), Path("flag.json"))
            self.assertEqual(session_status.resolve_config_path(None), Path("from-env.json"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDE_SESSION_STATUS_CONFIG", None)
            self.assertEqual(session_status.resolve_config_path(None), session_status.DEFAULT_CONFIG)

    def test_example_config_in_the_repo_is_valid(self):
        example = Path(__file__).resolve().parents[1] / "etc" / "session-status.example.json"
        config = session_status.load_config(example)
        self.assertTrue(len(config.checks) >= 3)
        self.assertTrue(config.docker)


class CollectTest(unittest.TestCase):
    def collected(self, config, names=(), port_ok=True, docker=True, **paths):
        with mock.patch.object(session_status, "process_names", return_value=frozenset(names)), \
                mock.patch.object(session_status, "port_open", return_value=port_ok), \
                mock.patch.object(session_status, "docker_engine_up", return_value=docker):
            return session_status.collect(config, **paths)

    def test_process_check_uses_the_process_list_not_ports(self):
        config = Config((Check("Mon", process="mon.exe"),), False)
        self.assertTrue(self.collected(config, names={"mon.exe"}, port_ok=False).results[0].up)
        self.assertFalse(self.collected(config, names={"chrome.exe"}, port_ok=True).results[0].up)

    def test_port_check_uses_the_port(self):
        config = Config((Check("Web", port=3000),), False)
        self.assertTrue(self.collected(config, port_ok=True).results[0].up)
        self.assertFalse(self.collected(config, port_ok=False).results[0].up)

    def test_results_keep_config_order_and_hints(self):
        config = Config((Check("B", port=2, hint="h"), Check("A", port=1)), False)
        results = self.collected(config).results
        self.assertEqual([r.name for r in results], ["B", "A"])
        self.assertEqual(results[0].hint, "h")

    def test_docker_is_none_unless_requested(self):
        self.assertIsNone(self.collected(Config((), False)).docker_up)
        self.assertFalse(self.collected(Config((), True), docker=False).docker_up)

    def test_no_process_check_means_no_process_list_call(self):
        with mock.patch.object(session_status, "process_names") as names, \
                mock.patch.object(session_status, "port_open", return_value=True):
            session_status.collect(Config((Check("Web", port=1),), False))
        names.assert_not_called()

    def test_connector_names_are_read_from_the_given_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp = Path(tmp) / "mcp.json"
            parked = Path(tmp) / "parked.json"
            mcp.write_text(json.dumps({"mcpServers": {"b": {"env": {"K": "secret-value"}}, "a": {}}}))
            parked.write_text(json.dumps({"servers": {"z": {}}}))
            state = self.collected(Config((), False), mcp_file=mcp, parked_file=parked)
        self.assertEqual(state.connectors_on, ("a", "b"))
        self.assertEqual(state.connectors_parked, ("z",))
        self.assertNotIn("secret-value", session_status.render(state).user_text)


class MainTest(unittest.TestCase):
    def run_main(self, argv, env=None):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("{}")), redirect_stdout(out), \
                mock.patch.dict(os.environ, env or {}):
            code = session_status.main(argv)
        return code, out.getvalue()

    def test_main_never_breaks_the_session(self):
        with mock.patch.object(session_status, "collect", side_effect=RuntimeError("boom")):
            code, text = self.run_main([])
        self.assertEqual(code, 0)
        self.assertEqual(text.strip(), "{}")

    def test_main_with_no_config_file_still_prints_connectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp = Path(tmp) / "mcp.json"
            mcp.write_text(json.dumps({"mcpServers": {"files": {}}}))
            code, text = self.run_main(
                ["--config", str(Path(tmp) / "absent.json"), "--mcp-file", str(mcp),
                 "--parked-file", str(Path(tmp) / "none.json")]
            )
        self.assertEqual(code, 0)
        self.assertIn("files", json.loads(text)["systemMessage"])

    def test_main_reads_the_config_from_the_env_var(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "c.json"
            cfg.write_text(json.dumps({"checks": [{"name": "Web", "port": 3000, "hint": "no site"}]}))
            with mock.patch.object(session_status, "port_open", return_value=False):
                code, text = self.run_main(
                    ["--mcp-file", str(Path(tmp) / "m.json"), "--parked-file", str(Path(tmp) / "p.json")],
                    env={"CLAUDE_SESSION_STATUS_CONFIG": str(cfg)},
                )
        self.assertEqual(code, 0)
        self.assertIn("Web is down: no site", json.loads(text)["systemMessage"])


class ProbeTest(unittest.TestCase):
    def test_closed_port_gives_up_quickly(self):
        started = time.monotonic()
        self.assertFalse(session_status.port_open(1, timeout=0.3))
        self.assertLess(time.monotonic() - started, 1.5)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_process_names_sees_this_python_process_fast(self):
        started = time.monotonic()
        names = session_status.process_names()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(any(n.startswith("python") for n in names), names)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_docker_check_falls_back_to_the_process_list(self):
        with mock.patch("os.listdir", side_effect=OSError):
            self.assertTrue(session_status.docker_engine_up(frozenset({"docker desktop.exe"})))
            self.assertFalse(session_status.docker_engine_up(frozenset({"chrome.exe"})))


if __name__ == "__main__":
    unittest.main()
