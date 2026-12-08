"""Unit tests for pure-stdlib ANSI TUI rendering invariants and CLI modes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agy_monitor.ansi import sparkline_multiline, strip_ansi, vis_len
from agy_monitor.i18n import get_translator
from agy_monitor.paths import repo_root
from agy_monitor.tui import TAB_BAR_ROW, TuiState, _handle_mouse_sgr, _tab_hit_ranges, render_frame


def _sample_snapshot() -> dict:
    now = time.time()
    return {
        "generated_at": now,
        "today": "2026-12-08",
        "active_session": {
            "conversation_id": "26dbc94f-7f6e-41a7-8223-5cf3928203c3",
            "workspace": "/workspace/agy-cli-monitor",
            "model": "gemini-4-neon-xhigh",
            "agent_state": "working",
            "plan_tier": "pro",
            "is_live": True,
            "context_used": 75_000,
            "context_limit": 200_000,
            "context_pct": 37.5,
            "context_estimated": True,
            "uncached_input": 80_000,
            "cache_read": 320_000,
            "output_tokens": 9_500,
            "total_tokens": 409_500,
            "cache_hit_pct": 80.0,
            "cost_usd": 0.48,
            "cache_savings_usd": 0.86,
            "cost_estimated": False,
            "steps_count": 9,
            "user_turns": 3,
            "compactions": 1,
            "subagent_calls": 2,
            "burn_rate_usd_hr": 1.92,
            "burn_rate_tok_min": 4200.0,
            "avg_tps": 64.5,
            "step_costs": [0.05, 0.03, 0.06, 0.04, 0.08, 0.12, 0.04, 0.03, 0.03],
            "step_tokens": [17000, 6000, 11000, 8000, 19000, 12000, 5000, 2500, 3500],
        },
        "quotas": [
            {
                "name": "5h_window",
                "remaining_pct": 82.0,
                "used_pct": 18.0,
                "reset_in_seconds": 11400,
                "reset_time": "",
                "disabled": False,
            }
        ],
        "recent_steps": [
            {
                "step_index": 9,
                "created_at": now - 5,
                "model": "gemini-4-neon-xhigh",
                "uncached_input": 2182,
                "cache_read": 73013,
                "output_tokens": 983,
                "total_prompt": 75195,
                "cache_hit_pct": 97.1,
                "cost_usd": 0.043,
                "tool_count": 2,
                "has_subagent": True,
                "compaction": True,
                "duration_s": 8.0,
            }
        ],
        "models_session": [
            {
                "model": "gemini-4-neon-xhigh",
                "steps": 9,
                "uncached_input": 80_000,
                "cache_read": 320_000,
                "output_tokens": 9_500,
                "cache_hit_pct": 80.0,
                "cost_usd": 0.48,
                "cache_savings_usd": 0.86,
                "share_pct": 100.0,
            }
        ],
        "models_all": [
            {
                "model": "gemini-4-neon-xhigh",
                "steps": 9,
                "uncached_input": 80_000,
                "cache_read": 320_000,
                "output_tokens": 9_500,
                "cache_hit_pct": 80.0,
                "cost_usd": 0.48,
                "cache_savings_usd": 0.86,
                "share_pct": 100.0,
            }
        ],
        "history": {
            "today_cost": 0.48,
            "today_tokens": 409_500,
            "week_cost": 1.25,
            "month_cost": 4.80,
            "all_time_cost": 4.80,
            "all_time_tokens": 2_000_000,
            "daily_series": [
                {"date": f"2026-12-{d:02d}", "cost_usd": d * 0.05, "tokens": 10000, "cache_hit_pct": 80.0, "sessions": 1}
                for d in range(1, 15)
            ],
            "top_sessions": [
                {
                    "conversation_id": "26dbc94f-7f6e-41a7-8223-5cf3928203c3",
                    "workspace": "/workspace/agy-cli-monitor",
                    "model": "gemini-4-neon-xhigh",
                    "last_seen": now,
                    "steps": 9,
                    "cost_usd": 0.48,
                    "tokens": 409_500,
                }
            ],
        },
        "alerts": ["Compactação detectada (1x)"],
    }


class TestTuiRender(unittest.TestCase):
    def test_all_tabs_and_sizes_respect_width_and_height(self) -> None:
        snap = _sample_snapshot()
        for tab in (1, 2, 3, 4):
            for width, height in ((36, 20), (44, 30), (80, 35)):
                lines = render_frame(snap, width, height, TuiState(tab=tab, color=True))
                self.assertEqual(len(lines), height, f"tab={tab} size={width}x{height}")
                for idx, line in enumerate(lines):
                    self.assertLessEqual(
                        vis_len(line),
                        width,
                        f"overflow tab={tab} line={idx} vis={vis_len(line)} > {width}",
                    )

    def test_cli_once_and_json_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["AGY_MONITOR_DATA_DIR"] = td
            env["AGY_BRAIN_DIR"] = td  # empty brain dir

            script = str(repo_root() / "bin" / "agy-monitor")
            proc_once = subprocess.run(
                [sys.executable, script, "--once", "--width", "44", "--height", "24", "--no-usage-poll"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_once.returncode, 0, proc_once.stderr)
            self.assertEqual(len(proc_once.stdout.splitlines()), 24)

            proc_json = subprocess.run(
                [sys.executable, script, "--json", "--no-usage-poll"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
            parsed = json.loads(proc_json.stdout)
            self.assertIn("active_session", parsed)
            self.assertIn("history", parsed)

    def test_section_titles_have_blank_lines_above_and_below(self) -> None:
        snap = _sample_snapshot()
        for tab in (1, 2, 3, 4):
            lines = [strip_ansi(l) for l in render_frame(snap, 44, 40, TuiState(tab=tab, color=False, lang="pt-BR"))]
            section_indices = [i for i, l in enumerate(lines) if l.startswith("── ")]
            self.assertGreater(len(section_indices), 0, f"tab={tab} has no section titles")
            for idx in section_indices:
                self.assertGreater(idx, 0, f"tab={tab} section at index 0 missing top blank line")
                self.assertEqual(lines[idx - 1].strip(), "", f"tab={tab} missing blank line above {lines[idx]}")
                if idx + 1 < len(lines):
                    self.assertEqual(lines[idx + 1].strip(), "", f"tab={tab} missing blank line below {lines[idx]}")

    def test_tab_bar_spacing_and_fixed_background(self) -> None:
        snap = _sample_snapshot()
        raw_lines = render_frame(snap, 44, 30, TuiState(tab=2, color=True, lang="pt-BR"))
        self.assertEqual(strip_ansi(raw_lines[1]).strip(), "")
        self.assertEqual(strip_ansi(raw_lines[3]).strip(), "")
        tab_bar = raw_lines[2]
        self.assertEqual(vis_len(tab_bar), 44)
        self.assertIn("48;2;30;38;52", tab_bar)
        self.assertIn("48;2;56;86;126", tab_bar)

    def test_footer_is_clear_and_contextual_per_tab(self) -> None:
        snap = _sample_snapshot()
        # Tab 1 auto: shows Abas/Rolar/Idioma(pt) and Atualizar/Sair, no Escopo or Auto
        f1 = render_frame(snap, 44, 30, TuiState(tab=1, color=True, lang="pt-BR"))[-2:]
        self.assertEqual(vis_len(f1[0]), 44)
        self.assertEqual(vis_len(f1[1]), 44)
        self.assertIn("48;2;26;33;46", f1[0])
        p1 = strip_ansi(f1[0]) + "\n" + strip_ansi(f1[1])
        self.assertIn("1-4 Abas", p1)
        self.assertIn("Idioma(pt)", p1)
        self.assertIn("r Atualizar", p1)
        self.assertIn("q Sair", p1)
        self.assertNotIn("Escopo", p1)
        self.assertNotIn("Auto", p1)

        # Tab 1 pinned: shows f Auto
        f1_pin = [strip_ansi(l) for l in render_frame(snap, 44, 30, TuiState(tab=1, pinned_conv_id="c1", color=False, lang="pt-BR"))[-2:]]
        self.assertIn("f Auto", f1_pin[1])

        # Tab 3 Models: shows p Escopo
        f3 = [strip_ansi(l) for l in render_frame(snap, 44, 30, TuiState(tab=3, color=False, lang="pt-BR"))[-2:]]
        self.assertIn("p Escopo", f3[1])

        # Tab 4 Hist: shows ↵ Fixar and f Auto
        f4 = [strip_ansi(l) for l in render_frame(snap, 44, 30, TuiState(tab=4, color=False, lang="pt-BR"))[-2:]]
        self.assertIn("↵ Fixar", f4[1])
        self.assertIn("f Auto", f4[1])

    def test_mouse_sgr_tab_clicks_and_scroll(self) -> None:
        snap = _sample_snapshot()
        for loc in ("en", "ja", "zh"):
            st = TuiState(tab=1, scroll=0, lang=loc)
            ranges = _tab_hit_ranges(44, get_translator(loc))
            # Click tab 2 and tab 4 on TAB_BAR_ROW
            for target_idx, expected_tab in ((1, 2), (3, 4)):
                col = ranges[target_idx][0]
                self.assertTrue(_handle_mouse_sgr(f"\x1b[<0;{col};{TAB_BAR_ROW}M", 44, st, snap))
                self.assertEqual(st.tab, expected_tab)

        st_scroll = TuiState(tab=2, scroll=0, lang="en")
        self.assertTrue(_handle_mouse_sgr("\x1b[<65;10;10M", 44, st_scroll, snap))
        self.assertEqual(st_scroll.scroll, 1)
        self.assertTrue(_handle_mouse_sgr("\x1b[<64;10;10M", 44, st_scroll, snap))
        self.assertEqual(st_scroll.scroll, 0)

    def test_context_bar_full_width_and_4_row_cost_chart(self) -> None:
        # Direct helper test
        for vals in ([], [0.0, 0.0], [0.1, 0.25, 0.5, 1.0]):
            rows = sparkline_multiline(vals, width=44, height=4, color=True)
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertEqual(vis_len(row), 44)

        snap = _sample_snapshot()
        lines = [strip_ansi(l) for l in render_frame(snap, 44, 42, TuiState(tab=1, color=False, lang="en"))]
        # Context bar line should be full-width with exactly 1 space before "38%"
        ctx_bar = next(l for l in lines if "38%" in l and ("█" in l or "░" in l))
        self.assertEqual(len(ctx_bar), 44)
        self.assertTrue(ctx_bar.endswith(" 38%"))
        self.assertIn(ctx_bar[-5], ("█", "░"))

        # Cost/step header followed by 4 chart rows
        cost_hdr_idx = next(i for i, l in enumerate(lines) if l.startswith("Cost/step:"))
        chart_rows = lines[cost_hdr_idx + 1 : cost_hdr_idx + 5]
        self.assertEqual(len(chart_rows), 4)
        for row in chart_rows:
            self.assertEqual(len(row), 44)

        # History tab 4-row daily trend chart
        hist_lines = [strip_ansi(l) for l in render_frame(snap, 44, 30, TuiState(tab=4, color=False, lang="en"))]
        trend_idx = next(i for i, l in enumerate(hist_lines) if l.startswith("14d trend:"))
        hist_chart = hist_lines[trend_idx + 1 : trend_idx + 5]
        self.assertEqual(len(hist_chart), 4)
        for row in hist_chart:
            self.assertEqual(len(row), 44)


if __name__ == "__main__":
    unittest.main()
