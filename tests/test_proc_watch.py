"""Unit tests for process and tmux pane auto-exit watcher."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from agy_monitor.proc_watch import (
    find_ancestor_agy_pid,
    find_descendant_agy_pid,
    is_pid_alive,
    should_auto_exit,
)


class TestProcWatch(unittest.TestCase):
    def test_is_pid_alive(self) -> None:
        self.assertTrue(is_pid_alive(os.getpid()))
        self.assertFalse(is_pid_alive(-1))
        self.assertFalse(is_pid_alive(999_999_999))

    def test_find_descendant_agy_pid(self) -> None:
        table = {
            100: (1, "bash"),
            200: (100, "agy"),
            300: (200, "python3"),
        }
        self.assertEqual(find_descendant_agy_pid(100, proc_table=table), 200)
        # Direct agy pane (no shell wrapper)
        direct_table = {100: (1, "agy")}
        self.assertEqual(find_descendant_agy_pid(100, proc_table=direct_table), 100)
        # No agy child
        no_agy = {100: (1, "bash"), 150: (100, "vim")}
        self.assertIsNone(find_descendant_agy_pid(100, proc_table=no_agy))

    def test_find_ancestor_agy_pid(self) -> None:
        table = {
            10: (1, "bash"),
            20: (10, "agy"),
            30: (20, "sh"),
            40: (30, "python3"),
        }
        self.assertEqual(find_ancestor_agy_pid(start_pid=40, proc_table=table), 20)
        self.assertIsNone(find_ancestor_agy_pid(start_pid=10, proc_table=table))

    def test_should_auto_exit_rules(self) -> None:
        # Standalone mode: never auto-exits
        self.assertFalse(should_auto_exit(None, None, None, False))

        # Dead watch_pid -> auto-exit
        with mock.patch("agy_monitor.proc_watch.is_pid_alive", return_value=False):
            self.assertTrue(should_auto_exit(12345, "%6", None, True))
        with mock.patch("agy_monitor.proc_watch.is_pid_alive", return_value=True):
            self.assertFalse(should_auto_exit(12345, "%6", None, True))

        # Pane gone -> auto-exit
        with mock.patch("agy_monitor.proc_watch.pane_current_command", return_value=None):
            self.assertTrue(should_auto_exit(None, "%6", None, False))

        # Pane was running agy, then returned to bash -> auto-exit
        with mock.patch("agy_monitor.proc_watch.pane_current_command", return_value="bash"):
            self.assertTrue(should_auto_exit(None, "%6", None, True))
            self.assertFalse(should_auto_exit(None, "%6", None, False))

        # Pane still running agy -> stay alive
        with mock.patch("agy_monitor.proc_watch.pane_current_command", return_value="agy"):
            self.assertFalse(should_auto_exit(None, "%6", None, True))


if __name__ == "__main__":
    unittest.main()
