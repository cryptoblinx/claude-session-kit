"""Tests for mcp_toggle.py (run: python -m unittest discover -s test)."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "mcp_toggle", Path(__file__).resolve().parents[1] / "mcp_toggle.py"
)
mcp_toggle = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mcp_toggle)

SECRET = "sk-test-NOT-A-REAL-KEY"
START = {
    "mcpServers": {
        "files": {"command": "npx", "args": ["-y", "server-filesystem"]},
        "video": {"command": "node", "args": ["video.mjs"], "env": {"API_KEY": SECRET}},
        "design": {"type": "http", "url": "https://example.test/mcp"},
    },
    "otherTopLevelKey": {"keep": True},
}


class McpToggleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mcp = root / ".mcp.json"
        self.parked = root / "parked.json"
        self.backups = root / "backups"
        self.mcp.write_text(json.dumps(START, indent=2), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = mcp_toggle.main(
                [*args, "--mcp-file", str(self.mcp), "--parked-file", str(self.parked), "--backups", str(self.backups)]
            )
        return code, out.getvalue()

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_off_moves_only_that_server_and_keeps_everything_else(self):
        code, _ = self.run_cli("off", "video")
        self.assertEqual(code, 0)
        active = self.read(self.mcp)
        self.assertEqual(sorted(active["mcpServers"]), ["design", "files"])
        self.assertEqual(active["otherTopLevelKey"], {"keep": True})
        self.assertIn("video", self.read(self.parked)["servers"])

    def test_on_restores_the_exact_config(self):
        self.run_cli("off", "video")
        code, _ = self.run_cli("on", "video")
        self.assertEqual(code, 0)
        self.assertEqual(self.read(self.mcp), START)
        self.assertEqual(self.read(self.parked)["servers"], {})

    def test_unknown_or_repeated_requests_change_nothing(self):
        before = self.mcp.read_bytes()
        self.assertEqual(self.run_cli("off", "nope")[0], 1)
        self.assertEqual(self.run_cli("on", "video")[0], 1)  # already on
        self.assertEqual(self.mcp.read_bytes(), before)
        self.run_cli("off", "video")
        code, message = self.run_cli("off", "video")
        self.assertEqual(code, 1)
        self.assertIn("already parked", message)

    def test_writes_a_backup_before_changing(self):
        original = self.mcp.read_bytes()
        self.run_cli("off", "video")
        backups = list(self.backups.glob(".mcp.json.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)

    def test_output_never_contains_secrets_and_files_use_lf(self):
        outputs = [self.run_cli("off", "video")[1], self.run_cli("status")[1], self.run_cli("on", "video")[1]]
        for text in outputs:
            self.assertNotIn(SECRET, text)
        for path in (self.mcp, self.parked):
            self.assertNotIn(b"\r\n", path.read_bytes())

    def test_status_lists_names_of_both_groups(self):
        self.run_cli("off", "video")
        _, text = self.run_cli("status")
        self.assertIn("Active: design, files", text)
        self.assertIn("Parked: video", text)

    def test_status_with_nothing_says_none(self):
        self.mcp.write_text("{}", encoding="utf-8")
        _, text = self.run_cli("status")
        self.assertIn("Active: (none)", text)
        self.assertIn("Parked: (none)", text)

    def test_paths_can_come_from_environment_variables(self):
        env = {
            "CLAUDE_MCP_FILE": str(self.mcp),
            "CLAUDE_MCP_PARKED_FILE": str(self.parked),
            "CLAUDE_MCP_BACKUPS": str(self.backups),
        }
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(out):
            code = mcp_toggle.main(["off", "video"])
        self.assertEqual(code, 0)
        self.assertIn("video", self.read(self.parked)["servers"])

    def test_missing_name_is_an_argument_error(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            mcp_toggle.main(["off"])


if __name__ == "__main__":
    unittest.main()
