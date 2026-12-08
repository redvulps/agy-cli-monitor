"""Unit tests for statusLine bridge and lifecycle hooks (including /monitor intercept)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agy_monitor.ansi import strip_ansi
from agy_monitor.hooks import extract_monitor_command, handle_hook_payload
from agy_monitor.live import read_live_snapshot
from agy_monitor.statusline import process_statusline
from agy_monitor.tmux_ctrl import ToggleResult


class TestStatuslineAndHooks(unittest.TestCase):
    def test_statusline_writes_snapshot_and_renders(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            live_d = Path(td) / "live"
            db = Path(td) / "usage.db"
            payload = {
                "conversation_id": "sess-123",
                "model": {"id": "gemini-4-neon-xhigh"},
                "agent_state": "working",
                "cwd": "/tmp/demo",
                "context_window": {
                    "used_tokens": 40_000,
                    "context_window_size": 200_000,
                    "used_percentage": 20.0,
                },
                "quota": {
                    "rolling_5h": {"remaining_fraction": 0.84, "reset_in_seconds": 7200}
                },
            }

            line = process_statusline(
                raw_stdin=json.dumps(payload),
                live_directory=live_d,
                store_path=db,
                style_name="full",
                color=True,
            )
            plain = strip_ansi(line)
            self.assertIn("gem-4-neon", plain)
            self.assertIn("20%", plain)
            self.assertIn("84%", plain)

            snap = read_live_snapshot(live_d, "sess-123")
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertEqual(snap["payload"]["conversation_id"], "sess-123")

    def test_preinvocation_intercepts_slash_monitor_zero_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "usage.db"
            with mock.patch(
                "agy_monitor.hooks.toggle_sidebar",
                return_value=ToggleResult(True, "open", "%9", "Sidebar aberta (right, 48 cols, pane %9)."),
            ) as mocked:
                resp = handle_hook_payload(
                    {
                        "hookEventName": "PreInvocation",
                        "conversationId": "conv-1",
                        "lastUserInput": "/monitor open width 48",
                        "modelName": "gemini-4-neon",
                        "cwd": "/repo",
                    },
                    store_path=db,
                    env={"AGY_MONITOR_INTERCEPT_SLASH": "1"},
                )

            mocked.assert_called_once()
            self.assertEqual(resp.get("terminationBehavior"), "terminate")
            steps = resp.get("injectSteps", [])
            self.assertEqual(len(steps), 1)
            sys_msg = steps[0]["systemMessage"]
            self.assertIn("pane %9", sys_msg["systemMessage"])
            self.assertNotIn("metadata", sys_msg)

    def test_preinvocation_intercepts_namespaced_slash_monitor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "usage.db"
            with mock.patch(
                "agy_monitor.hooks.toggle_sidebar",
                return_value=ToggleResult(True, "open", "%12", "Sidebar aberta (right, 44 cols, pane %12)."),
            ) as mocked:
                resp = handle_hook_payload(
                    {
                        "hookEventName": "PreInvocation",
                        "conversationId": "conv-ns",
                        "lastUserInput": "/agy-cli-monitor:monitor",
                        "modelName": "gemini-4-neon",
                        "cwd": "/repo",
                    },
                    store_path=db,
                    env={"AGY_MONITOR_INTERCEPT_SLASH": "1"},
                )

            mocked.assert_called_once()
            self.assertEqual(resp.get("terminationBehavior"), "terminate")

    def test_extract_monitor_command_variants(self) -> None:
        self.assertEqual(extract_monitor_command("/monitor"), "")
        self.assertEqual(extract_monitor_command("/agy-cli-monitor:monitor"), "")
        self.assertEqual(extract_monitor_command("/agy-cli-monitor:monitor popup"), "popup")
        wrapped = (
            "<USER_REQUEST>\n/agy-cli-monitor:monitor tab 2\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\n<SKILL>...</SKILL>\n</ADDITIONAL_METADATA>"
        )
        self.assertEqual(extract_monitor_command(wrapped), "tab 2")
        with_skill = "/agy-cli-monitor:monitor\n<SKILL>The user has explicitly invoked...</SKILL>"
        self.assertEqual(extract_monitor_command(with_skill), "")
        self.assertIsNone(extract_monitor_command("como funciona o /monitor?"))
        self.assertIsNone(extract_monitor_command("/monitor\nexplique o codigo"))

    def test_preinvocation_only_intercepts_invocation_zero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "usage.db"
            with mock.patch("agy_monitor.hooks.toggle_sidebar") as mocked:
                resp = handle_hook_payload(
                    {
                        "hookEventName": "PreInvocation",
                        "conversationId": "conv-ns",
                        "invocationNum": 1,
                        "lastUserInput": "/agy-cli-monitor:monitor",
                        "modelName": "gemini-4-neon",
                    },
                    store_path=db,
                    env={"AGY_MONITOR_INTERCEPT_SLASH": "1"},
                )
            mocked.assert_not_called()
            self.assertEqual(resp, {})

    def test_preinvocation_passes_through_normal_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "usage.db"
            with mock.patch("agy_monitor.hooks.toggle_sidebar") as mocked:
                resp = handle_hook_payload(
                    {
                        "hookEventName": "PreInvocation",
                        "conversationId": "conv-2",
                        "lastUserInput": "como funciona o /monitor?",
                        "modelName": "gemini-4-neon",
                    },
                    store_path=db,
                    env={"AGY_MONITOR_INTERCEPT_SLASH": "1"},
                )
            mocked.assert_not_called()
            self.assertEqual(resp, {})

            from agy_monitor.store import UsageStore

            with UsageStore(db) as store:
                row = store.conn.execute(
                    "SELECT agent_state FROM sessions WHERE conversation_id = ?",
                    ("conv-2",),
                ).fetchone()
                self.assertEqual(row["agent_state"], "working")

            handle_hook_payload(
                {"hookEventName": "Stop", "conversationId": "conv-2"},
                store_path=db,
            )
            with UsageStore(db) as store:
                row = store.conn.execute(
                    "SELECT agent_state FROM sessions WHERE conversation_id = ?",
                    ("conv-2",),
                ).fetchone()
                self.assertEqual(row["agent_state"], "idle")


if __name__ == "__main__":
    unittest.main()
