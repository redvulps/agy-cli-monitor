"""Unit tests for tmux sidebar controller (TMUX vs TMUX_SOCKET+TMUX_PANE)."""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from agy_monitor.tmux_ctrl import build_monitor_command, detect_tmux, parse_monitor_args, toggle_sidebar


class TestTmuxController(unittest.TestCase):
    def test_detect_tmux_via_socket_and_pane(self) -> None:
        ctx = detect_tmux(
            env={
                "TMUX_PROGRAM": "/usr/bin/tmux",
                "TMUX_SOCKET": "/tmp/tmux-1000/default",
                "TMUX_PANE": "%6",
            }
        )
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertEqual(ctx.base_cmd, ["/usr/bin/tmux", "-S", "/tmp/tmux-1000/default"])
        self.assertEqual(ctx.target_pane, "%6")

    def test_detect_tmux_standard_env(self) -> None:
        ctx = detect_tmux(
            env={
                "TMUX": "/tmp/tmux-1000/default,123,0",
                "TMUX_PANE": "%2",
                "TMUX_PROGRAM": "/usr/bin/tmux",
            }
        )
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertEqual(ctx.base_cmd, ["/usr/bin/tmux"])
        self.assertEqual(ctx.target_pane, "%2")

    def test_outside_tmux_returns_graceful_message(self) -> None:
        res = toggle_sidebar(action="toggle", env={"AGY_MONITOR_NO_SOCKET_PROBE": "1"})
        self.assertFalse(res.ok)
        self.assertEqual(res.state, "unavailable")
        self.assertIn("agy-monitor", res.message)

    def test_toggle_opens_and_tags_pane_then_closes(self) -> None:
        env = {
            "TMUX_PROGRAM": "/usr/bin/tmux",
            "TMUX_SOCKET": "/tmp/tmux-1000/default",
            "TMUX_PANE": "%6",
        }

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "list-panes" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="%6\t\n", stderr="")
            if "split-window" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="%11\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("agy_monitor.tmux_ctrl.subprocess.run", side_effect=fake_run):
            res_open = toggle_sidebar(action="toggle", width=48, side="left", conversation_id="c1", env=env)

        self.assertTrue(res_open.ok)
        self.assertEqual(res_open.state, "open")
        self.assertEqual(res_open.pane_id, "%11")
        split_cmd = next(c for c in calls if "split-window" in c)
        self.assertIn("-b", split_cmd)
        self.assertIn("-l", split_cmd)
        self.assertIn("48", split_cmd)
        self.assertIn("-t", split_cmd)
        self.assertIn("%6", split_cmd)

        # Now toggle again when pane %11 is already tagged
        def fake_run_close(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if "list-panes" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="%6\t\n%11\t1\n", stderr="")
            if "kill-pane" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("agy_monitor.tmux_ctrl.subprocess.run", side_effect=fake_run_close):
            res_close = toggle_sidebar(action="toggle", env=env)

        self.assertTrue(res_close.ok)
        self.assertEqual(res_close.state, "closed")
        self.assertEqual(res_close.pane_id, "%11")

    def test_remote_tab_switch_when_already_open(self) -> None:
        env = {
            "TMUX_PROGRAM": "/usr/bin/tmux",
            "TMUX_SOCKET": "/tmp/tmux-1000/default",
            "TMUX_PANE": "%6",
        }
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "list-panes" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="%6\t\n%11\t1\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch("agy_monitor.tmux_ctrl.subprocess.run", side_effect=fake_run):
            res = toggle_sidebar(action="toggle", tab=3, lang="en", env=env)

        self.assertTrue(res.ok)
        self.assertEqual(res.state, "open")
        self.assertEqual(res.pane_id, "%11")
        send_cmd = next(c for c in calls if "send-keys" in c)
        self.assertEqual(send_cmd[-3:], ["-t", "%11", "3"])

    def test_popup_mode_uses_detached_display_popup(self) -> None:
        env = {
            "TMUX_PROGRAM": "/usr/bin/tmux",
            "TMUX_SOCKET": "/tmp/tmux-1000/default",
            "TMUX_PANE": "%6",
        }
        with (
            mock.patch(
                "agy_monitor.tmux_ctrl.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, stdout="%6\t100\tagy\n", stderr=""),
            ),
            mock.patch("agy_monitor.tmux_ctrl.subprocess.Popen") as mocked_popen,
        ):
            res = toggle_sidebar(action="popup", width=46, lang="en", env=env)
        self.assertTrue(res.ok)
        self.assertEqual(res.state, "popup")
        mocked_popen.assert_called_once()
        cmd = mocked_popen.call_args[0][0]
        self.assertIn("display-popup", cmd)
        self.assertIn("-E", cmd)
        self.assertIn("-x", cmd)
        self.assertIn("R", cmd)

    def test_build_monitor_command_auto_default_and_watcher_flags(self) -> None:
        cmd_auto = build_monitor_command(
            conversation_id="conv-old",
            pin=False,
            watch_pid=4242,
            watch_pane="%6",
            watch_socket="/tmp/tmux-1000/default",
        )
        self.assertNotIn("--conversation", cmd_auto)
        self.assertNotIn("--pin", cmd_auto)
        self.assertIn("--watch-pid 4242", cmd_auto)
        self.assertIn("--watch-pane %6", cmd_auto)
        self.assertIn("--watch-socket /tmp/tmux-1000/default", cmd_auto)

        cmd_pin = build_monitor_command(conversation_id="conv-pinned", pin=True)
        self.assertIn("--conversation conv-pinned --pin", cmd_pin)

    def test_parse_monitor_args(self) -> None:
        self.assertEqual(parse_monitor_args("open left width 52 tab 3 lang jp"), ("open", 52, "left", 3, "ja"))
        self.assertEqual(parse_monitor_args(""), ("toggle", 44, "right", None, None))


if __name__ == "__main__":
    unittest.main()
