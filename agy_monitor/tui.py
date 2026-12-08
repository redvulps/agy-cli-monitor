"""Interactive zero-dependency 24-bit ANSI terminal sidebar TUI."""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import signal
import sys
import termios
import threading
import time
import tty
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .ansi import (
    C_AMBER,
    C_BG_ALERT,
    C_BG_HEADER,
    C_BG_TAB_ACTIVE,
    C_BG_TAB_BAR,
    C_BLUE,
    C_CYAN,
    C_DIM,
    C_GREEN,
    C_MUTED,
    C_PURPLE,
    C_RED,
    C_TAB_INACTIVE_FG,
    C_TEAL,
    C_WHITE,
    fg,
    fmt_duration,
    fmt_pct,
    fmt_tokens,
    fmt_usd,
    hbar,
    pad_ansi,
    short_model,
    sparkline_multiline,
    style,
    threshold_color,
    vis_len,
)
from .i18n import Translator, detect_locale, get_translator, next_locale, save_locale_pref
from .live import poll_agy_usage
from .metrics import compute_dashboard_snapshot
from .paths import brain_dir, db_path, live_dir
from .pricing import PricingTable
from .proc_watch import pane_current_command, should_auto_exit
from .store import UsageStore


@dataclass
class TuiState:
    tab: int = 1
    scroll: int = 0
    model_scope_all: bool = False
    pinned_conv_id: str | None = None
    selected_session_idx: int = 0
    color: bool = True
    lang: str = "en"


_MOUSE_SGR_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
TAB_BAR_ROW = 3


def _section_title(title: str, width: int, color: bool) -> str:
    label = f" {title} "
    rem = max(0, width - vis_len(label) - 2)
    line = (
        fg(C_DIM, "──", color=color)
        + style(label, fg_rgb=C_CYAN, bold=True, color=color)
        + fg(C_DIM, "─" * rem, color=color)
    )
    return pad_ansi(line, width)


def _add_section(lines: list[str], title: str, width: int, color: bool) -> None:
    if lines:
        lines.append("")
    lines.append(_section_title(title, width, color))
    lines.append("")


def _kv_line(left: str, right: str, width: int) -> str:
    r_len = vis_len(right)
    max_left = max(1, width - r_len - 1)
    l_clipped = pad_ansi(left, max_left)
    return pad_ansi(f"{l_clipped} {right}", width)


def _state_badge(state_str: str, is_live: bool, color: bool, tr: Translator) -> str:
    st = (state_str or "idle").lower()
    if st in ("working", "running", "planning"):
        return fg(C_AMBER, f"● {tr.t('state.working')}", color=color)
    if st == "tool_use":
        return fg(C_AMBER, f"● {tr.t('state.tool_use')}", color=color)
    if st == "reviewing":
        return fg(C_BLUE, f"● {tr.t('state.reviewing')}", color=color)
    if st == "initializing":
        return fg(C_BLUE, f"● {tr.t('state.initializing')}", color=color)
    if st == "authenticating":
        return fg(C_BLUE, f"● {tr.t('state.authenticating')}", color=color)
    if st == "error":
        return fg(C_RED, f"● {tr.t('state.error')}", color=color)
    if is_live:
        return fg(C_GREEN, f"● {tr.t('state.idle')}", color=color)
    return fg(C_MUTED, f"○ {tr.t('state.saved')}", color=color)


def _tabs_spec(width: int, tr: Translator) -> list[tuple[int, str]]:
    mod_key = "tab.models" if width >= 46 else "tab.models_short"
    return [
        (1, tr.t("tab.live")),
        (2, tr.t("tab.steps")),
        (3, tr.t(mod_key)),
        (4, tr.t("tab.hist")),
    ]


def _tab_hit_ranges(width: int, tr: Translator) -> list[tuple[int, int, int]]:
    """Return 1-indexed (start_col, end_col, tab_num) click ranges for TAB_BAR_ROW."""
    ranges: list[tuple[int, int, int]] = []
    col = 1
    for idx, (num, label) in enumerate(_tabs_spec(width, tr)):
        if idx > 0:
            col += 1
        cell_w = vis_len(f" {label} ")
        ranges.append((col, col + cell_w - 1, num))
        col += cell_w
    return ranges


def _render_header(snapshot: dict[str, Any], width: int, state: TuiState, tr: Translator) -> list[str]:
    color = state.color
    sess = snapshot["active_session"]
    mode_tag = (
        fg(C_AMBER, tr.t("badge.pin"), color=color)
        if state.pinned_conv_id
        else fg(C_TEAL, tr.t("badge.auto"), color=color)
    )
    badge = style(" AGY MONITOR ", fg_rgb=C_WHITE, bg_rgb=C_BG_HEADER, bold=True, color=color)
    top = _kv_line(badge, f"{_state_badge(sess['agent_state'], sess['is_live'], color, tr)} {mode_tag}", width)

    sep = style(" ", bg_rgb=C_BG_TAB_BAR, color=color)
    tab_parts: list[str] = []
    for num, label in _tabs_spec(width, tr):
        if state.tab == num:
            tab_parts.append(style(f" {label} ", fg_rgb=C_WHITE, bg_rgb=C_BG_TAB_ACTIVE, bold=True, color=color))
        else:
            tab_parts.append(style(f" {label} ", fg_rgb=C_TAB_INACTIVE_FG, bg_rgb=C_BG_TAB_BAR, color=color))
    joined = sep.join(tab_parts)
    rem = max(0, width - vis_len(joined))
    if rem > 0:
        joined += style(" " * rem, bg_rgb=C_BG_TAB_BAR, color=color)
    tab_line = pad_ansi(joined, width)
    return [top, "", tab_line, ""]


def _localized_alerts(snapshot: dict[str, Any], tr: Translator) -> list[str]:
    items = snapshot.get("alert_items")
    if isinstance(items, list) and items:
        out: list[str] = []
        for item in items:
            if isinstance(item, dict) and item.get("code"):
                params = item.get("params") if isinstance(item.get("params"), dict) else {}
                out.append(tr.t(str(item["code"]), **params))
        return out
    return [str(a) for a in snapshot.get("alerts", [])]


def _render_live_tab(snapshot: dict[str, Any], width: int, body_h: int, state: TuiState, tr: Translator) -> list[str]:
    color = state.color
    s = snapshot["active_session"]
    hist = snapshot["history"]
    quotas = snapshot["quotas"]
    alerts = _localized_alerts(snapshot, tr)

    lines: list[str] = []
    conv_short = (s["conversation_id"][:8] + "…") if len(s["conversation_id"]) > 9 else (s["conversation_id"] or tr.t("lbl.none"))
    model_str = short_model(s["model"], max_len=max(12, width - 16))
    lines.append(_kv_line(style(model_str, fg_rgb=C_WHITE, bold=True, color=color), fg(C_MUTED, conv_short, color=color), width))

    if s["workspace"]:
        ws_name = os.path.basename(s["workspace"].rstrip("/")) or s["workspace"]
        plan = f" · {s['plan_tier']}" if s["plan_tier"] else ""
        lines.append(pad_ansi(fg(C_MUTED, f"{tr.t('lbl.ws')}: {ws_name}{plan}", color=color), width))

    # Context window
    _add_section(lines, tr.t("sec.context"), width, color)
    ctx_pct = float(s["context_pct"])
    ctx_rgb = threshold_color(ctx_pct) if s["context_limit"] > 0 else C_CYAN
    if s["context_limit"] > 0:
        pct_str = fmt_pct(ctx_pct)
        bar_w = max(1, width - vis_len(pct_str) - 1)
        bar = hbar(ctx_pct / 100.0, bar_w, fill_rgb=ctx_rgb, color=color)
        lines.append(pad_ansi(f"{bar} {fg(ctx_rgb, pct_str, color=color)}", width))
        limit_prefix = "~" if s.get("context_estimated") else ""
        lines.append(
            _kv_line(
                fg(C_MUTED, f"{fmt_tokens(s['context_used'])} / {limit_prefix}{fmt_tokens(s['context_limit'])}", color=color),
                fg(C_MUTED, tr.t("lbl.steps_n", n=s["steps_count"]), color=color),
                width,
            )
        )
    else:
        lines.append(
            _kv_line(
                fg(C_MUTED, tr.t("lbl.current_prompt"), color=color),
                fg(C_CYAN, f"{fmt_tokens(s['context_used'])} ({tr.t('lbl.steps_n', n=s['steps_count'])})", color=color),
                width,
            )
        )

    # Cost & burn rate
    _add_section(lines, tr.t("sec.costs"), width, color)
    est_mark = "~" if s["cost_estimated"] else ""
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.session"), color=color),
            style(f"{est_mark}{fmt_usd(s['cost_usd'])}", fg_rgb=C_PURPLE, bold=True, color=color),
            width,
        )
    )
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.cache_saved"), color=color),
            fg(C_GREEN, f"+{fmt_usd(s['cache_savings_usd'])}", color=color),
            width,
        )
    )
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.today_total"), color=color),
            fg(C_WHITE, f"{fmt_usd(hist['today_cost'])} / {fmt_usd(hist['all_time_cost'])}", color=color),
            width,
        )
    )
    tps_str = f" · {s['avg_tps']:.0f} t/s" if s["avg_tps"] is not None else ""
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.burn_rate"), color=color),
            fg(C_AMBER, f"{fmt_usd(s['burn_rate_usd_hr'])}/h · {fmt_tokens(s['burn_rate_tok_min'])}/m{tps_str}", color=color),
            width,
        )
    )

    # Tokens & Cache
    _add_section(lines, tr.t("sec.tokens_cache"), width, color)
    cache_pct = float(s["cache_hit_pct"])
    cache_rgb = C_GREEN if cache_pct >= 70.0 else (C_AMBER if cache_pct >= 40.0 else C_RED)
    cache_lbl = tr.t("lbl.cache_hit")
    cache_bar_w = max(5, width - vis_len(cache_lbl) - 8)
    lines.append(
        _kv_line(
            fg(C_MUTED, cache_lbl, color=color),
            f"{hbar(cache_pct / 100.0, cache_bar_w, fill_rgb=cache_rgb, color=color)} {fg(cache_rgb, fmt_pct(cache_pct), color=color)}",
            width,
        )
    )
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.new_in_cache"), color=color),
            fg(C_WHITE, f"{fmt_tokens(s['uncached_input'])} / {fmt_tokens(s['cache_read'])}", color=color),
            width,
        )
    )
    lines.append(
        _kv_line(
            fg(C_MUTED, tr.t("lbl.out_subag"), color=color),
            fg(C_WHITE, f"{fmt_tokens(s['output_tokens'])} / {s['subagent_calls']}", color=color),
            width,
        )
    )

    # 4-row Cost/step chart
    if s["step_costs"]:
        costs = [float(v) for v in s["step_costs"]]
        max_cost = max(costs)
        lines.append(
            _kv_line(
                fg(C_MUTED, f"{tr.t('lbl.cost_step')}:", color=color),
                fg(C_DIM, f"max {fmt_usd(max_cost)}", color=color),
                width,
            )
        )
        lines.extend(sparkline_multiline(costs, width, height=4, color=color))

    # Quotas
    _add_section(lines, tr.t("sec.quotas"), width, color)
    active_quotas = [q for q in quotas if not q.get("disabled")]
    if active_quotas:
        for q in active_quotas[:6]:
            rem = float(q["remaining_pct"])
            used = float(q["used_pct"])
            q_rgb = threshold_color(used)
            name = short_model(str(q["name"]), max_len=10)
            pct_s = fmt_pct(rem)
            rst = fmt_duration(q.get("reset_in_seconds"))
            right = f"{fg(q_rgb, pct_s, color=color)} {fg(C_MUTED, rst, color=color)}"
            right_w = vis_len(f"{pct_s} {rst}")
            q_bar_w = max(4, width - 11 - right_w - 2)
            lines.append(
                _kv_line(
                    f"{fg(C_WHITE, f'{name:<10}', color=color)} {hbar(rem / 100.0, q_bar_w, fill_rgb=q_rgb, color=color)}",
                    right,
                    width,
                )
            )
    else:
        lines.append(pad_ansi(fg(C_MUTED, tr.t("lbl.waiting_usage"), color=color), width))

    # Alerts
    for alert in alerts[:2]:
        lines.append(pad_ansi(style(f" ! {alert} ", fg_rgb=C_WHITE, bg_rgb=C_BG_ALERT, color=color), width))

    max_scroll = max(0, len(lines) - body_h)
    offset = min(max(0, state.scroll), max_scroll)
    return lines[offset : offset + body_h]


def _render_steps_tab(snapshot: dict[str, Any], width: int, body_h: int, state: TuiState, tr: Translator) -> list[str]:
    color = state.color
    steps = snapshot["recent_steps"]
    lines: list[str] = []
    _add_section(lines, tr.t("sec.steps_n", n=len(steps)), width, color)
    lines.append(pad_ansi(fg(C_MUTED, tr.t("hdr.steps"), color=color), width))
    if not steps:
        lines.append(pad_ansi(fg(C_MUTED, tr.t("empty.steps"), color=color), width))
        return lines[:body_h]

    avail = max(1, body_h - len(lines))
    max_scroll = max(0, len(steps) - avail)
    offset = min(max(0, state.scroll), max_scroll)

    for st in steps[offset : offset + avail]:
        ts = datetime.fromtimestamp(st["created_at"]).strftime("%H:%M")
        u_in = fmt_tokens(st["uncached_input"])
        c_pct = fmt_pct(st["cache_hit_pct"])
        out = fmt_tokens(st["output_tokens"])
        cost = fmt_usd(st["cost_usd"])
        flags = ("C" if st["compaction"] else "") + ("S" if st["has_subagent"] else "")
        c_rgb = C_GREEN if st["cache_hit_pct"] >= 70.0 else (C_AMBER if st["cache_hit_pct"] >= 40.0 else C_RED)
        row = (
            f"{fg(C_MUTED, f'{ts:<6}', color=color)} "
            f"{fg(C_WHITE, f'{u_in:<6}', color=color)} "
            f"{fg(c_rgb, f'{c_pct:<6}', color=color)} "
            f"{fg(C_CYAN, f'{out:<6}', color=color)} "
            f"{fg(C_PURPLE, f'{cost:<7}', color=color)}"
            f"{fg(C_AMBER, flags, color=color)}"
        )
        lines.append(pad_ansi(row, width))
    return lines[:body_h]


def _render_models_tab(snapshot: dict[str, Any], width: int, body_h: int, state: TuiState, tr: Translator) -> list[str]:
    color = state.color
    scope_label = tr.t("scope.all") if state.model_scope_all else tr.t("scope.session")
    rows = snapshot["models_all"] if state.model_scope_all else snapshot["models_session"]
    lines: list[str] = []
    _add_section(lines, tr.t("sec.models", scope=scope_label), width, color)
    if not rows:
        lines.append(pad_ansi(fg(C_MUTED, tr.t("empty.models"), color=color), width))
        return lines[:body_h]

    bar_w = max(6, width - 22)
    for r in rows:
        if len(lines) + 2 > body_h:
            break
        name = short_model(r["model"], max_len=max(12, width - 16))
        lines.append(
            _kv_line(
                style(name, fg_rgb=C_WHITE, bold=True, color=color),
                f"{fg(C_PURPLE, fmt_usd(r['cost_usd']), color=color)} {fg(C_MUTED, fmt_pct(r['share_pct']), color=color)}",
                width,
            )
        )
        bar = hbar(r["share_pct"] / 100.0, bar_w, fill_rgb=C_CYAN, color=color)
        info = fg(C_MUTED, f"c:{fmt_pct(r['cache_hit_pct'])} {r['steps']}x", color=color)
        lines.append(_kv_line(bar, info, width))
    return lines[:body_h]


def _render_history_tab(snapshot: dict[str, Any], width: int, body_h: int, state: TuiState, tr: Translator) -> list[str]:
    color = state.color
    h = snapshot["history"]
    lines: list[str] = []
    _add_section(lines, tr.t("sec.history"), width, color)
    lines.extend(
        [
            _kv_line(
                fg(C_MUTED, tr.t("lbl.today_7d"), color=color),
                fg(C_WHITE, f"{fmt_usd(h['today_cost'])} / {fmt_usd(h['week_cost'])}", color=color),
                width,
            ),
            _kv_line(
                fg(C_MUTED, tr.t("lbl.month_total"), color=color),
                style(f"{fmt_usd(h['month_cost'])} / {fmt_usd(h['all_time_cost'])}", fg_rgb=C_PURPLE, bold=True, color=color),
                width,
            ),
        ]
    )
    daily = h["daily_series"]
    costs = [float(d["cost_usd"]) for d in daily]
    trend_lbl = tr.t("lbl.trend_days", days=len(daily))
    max_day = max(costs) if costs else 0.0
    lines.append(
        _kv_line(
            fg(C_MUTED, f"{trend_lbl}:", color=color),
            fg(C_DIM, f"max {fmt_usd(max_day)}", color=color),
            width,
        )
    )
    lines.extend(sparkline_multiline(costs, width, height=4, color=color))

    _add_section(lines, tr.t("sec.sessions"), width, color)
    sessions = h["top_sessions"]
    active_id = snapshot["active_session"]["conversation_id"]
    if not sessions:
        lines.append(pad_ansi(fg(C_MUTED, tr.t("empty.sessions"), color=color), width))
        return lines[:body_h]

    avail = max(1, body_h - len(lines))
    sel = max(0, min(state.selected_session_idx, len(sessions) - 1))
    start = max(0, sel - avail + 1)
    for idx in range(start, min(len(sessions), start + avail)):
        sess = sessions[idx]
        cid = sess["conversation_id"]
        short_id = cid[:8]
        mark = "▸" if idx == sel else ("*" if cid == active_id else " ")
        model_s = short_model(sess["model"], max_len=10)
        left = f"{mark} {short_id} {model_s}"
        right = f"{fmt_usd(sess['cost_usd'])} {sess['steps']}s"
        if idx == sel:
            lines.append(pad_ansi(style(f"{left}  {right}", fg_rgb=C_WHITE, bg_rgb=C_BG_TAB_ACTIVE, color=color), width))
        else:
            lines.append(_kv_line(fg(C_WHITE if cid == active_id else C_MUTED, left, color=color), fg(C_PURPLE, right, color=color), width))
    return lines[:body_h]


def _format_keybar(items: list[tuple[str, str]], width: int, color: bool) -> str:
    pad_ch = style(" ", bg_rgb=C_BG_HEADER, color=color)
    sep = style("  ", bg_rgb=C_BG_HEADER, color=color)
    chips: list[str] = []
    for key, label in items:
        k_part = style(key, fg_rgb=C_CYAN, bg_rgb=C_BG_HEADER, bold=True, color=color)
        l_part = style(f" {label}", fg_rgb=C_TAB_INACTIVE_FG, bg_rgb=C_BG_HEADER, color=color)
        chips.append(k_part + l_part)
    line = pad_ch + sep.join(chips)
    rem = max(0, width - vis_len(line))
    if rem > 0:
        line += style(" " * rem, bg_rgb=C_BG_HEADER, color=color)
    return pad_ansi(line, width)


def _render_footer(width: int, state: TuiState, tr: Translator) -> list[str]:
    row1_items = [
        ("1-4", tr.t("key.tabs")),
        ("↑↓", tr.t("key.scroll")),
        ("l", tr.t("key.lang", lang=tr.short_code)),
    ]
    if state.tab == 3:
        row2_items = [
            ("p", tr.t("key.scope")),
            ("r", tr.t("key.refresh")),
            ("q", tr.t("key.quit")),
        ]
    elif state.tab == 4:
        row2_items = [
            ("↵", tr.t("key.pin")),
            ("f", tr.t("key.auto")),
            ("r", tr.t("key.sync")),
            ("q", tr.t("key.quit")),
        ]
    elif state.pinned_conv_id:
        row2_items = [
            ("f", tr.t("key.auto")),
            ("r", tr.t("key.refresh")),
            ("q", tr.t("key.quit")),
        ]
    else:
        row2_items = [
            ("r", tr.t("key.refresh")),
            ("q", tr.t("key.quit")),
        ]
    return [
        _format_keybar(row1_items, width, state.color),
        _format_keybar(row2_items, width, state.color),
    ]


def render_frame(
    snapshot: dict[str, Any],
    width: int,
    height: int,
    state: TuiState | None = None,
) -> list[str]:
    """Pure renderer returning exact `height` lines each strictly <= `width` visible cells."""
    st = state if state is not None else TuiState()
    tr = get_translator(st.lang)
    w = max(24, int(width))
    h = max(8, int(height))

    header = _render_header(snapshot, w, st, tr)
    footer = _render_footer(w, st, tr)

    body_h = max(1, h - len(header) - len(footer))
    if st.tab == 1:
        body = _render_live_tab(snapshot, w, body_h, st, tr)
    elif st.tab == 2:
        body = _render_steps_tab(snapshot, w, body_h, st, tr)
    elif st.tab == 3:
        body = _render_models_tab(snapshot, w, body_h, st, tr)
    else:
        body = _render_history_tab(snapshot, w, body_h, st, tr)

    while len(body) < body_h:
        body.append(" " * w)

    frame = header + body[:body_h] + footer
    return [pad_ansi(line, w) for line in frame[:h]]


def _terminal_size(default_w: int = 44, default_h: int = 30) -> tuple[int, int]:
    sz = shutil.get_terminal_size((default_w, default_h))
    return max(24, sz.columns), max(8, sz.lines)


def _handle_mouse_sgr(
    seq: str,
    width: int,
    state: TuiState,
    snapshot: dict[str, Any],
) -> bool:
    """Handle SGR mouse events (\\x1b[<btn;col;rowM). Returns True if handled."""
    handled = False
    for m in _MOUSE_SGR_RE.finditer(seq):
        btn, col, row, kind = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
        handled = True
        if kind != "M":
            continue
        if btn == 0 and row == TAB_BAR_ROW:
            tr = get_translator(state.lang)
            for start_c, end_c, tab_num in _tab_hit_ranges(width, tr):
                if start_c <= col <= end_c:
                    state.tab = tab_num
                    state.scroll = 0
                    break
        elif btn == 64:
            _handle_key("k", state, snapshot)
        elif btn == 65:
            _handle_key("j", state, snapshot)
    return handled


def _handle_key(ch: str, state: TuiState, snapshot: dict[str, Any], persist_lang: bool = True) -> tuple[bool, bool]:
    """Return (should_quit, force_sync)."""
    if ch in ("q", "Q", "\x03"):
        return True, False
    if ch in ("1", "2", "3", "4"):
        state.tab = int(ch)
        state.scroll = 0
    elif ch == "\t":
        state.tab = (state.tab % 4) + 1
        state.scroll = 0
    elif ch in ("j", "J"):
        if state.tab == 4:
            max_i = max(0, len(snapshot["history"]["top_sessions"]) - 1)
            state.selected_session_idx = min(max_i, state.selected_session_idx + 1)
        else:
            state.scroll += 1
    elif ch in ("k", "K"):
        if state.tab == 4:
            state.selected_session_idx = max(0, state.selected_session_idx - 1)
        else:
            state.scroll = max(0, state.scroll - 1)
    elif ch in ("p", "P"):
        state.model_scope_all = not state.model_scope_all
    elif ch in ("f", "F"):
        state.pinned_conv_id = None
    elif ch in ("l", "L"):
        state.lang = next_locale(state.lang)
        if persist_lang:
            try:
                save_locale_pref(state.lang)
            except Exception:
                pass
    elif ch in ("r", "R"):
        return False, True
    elif ch in ("\r", "\n") and state.tab == 4:
        sessions = snapshot["history"]["top_sessions"]
        if 0 <= state.selected_session_idx < len(sessions):
            state.pinned_conv_id = sessions[state.selected_session_idx]["conversation_id"]
            state.tab = 1
            state.scroll = 0
    return False, False


def run_tui(
    once: bool = False,
    as_json: bool = False,
    width: int | None = None,
    height: int | None = None,
    interval: float = 1.0,
    conversation_id: str | None = None,
    pin: bool = False,
    tab: int = 1,
    color: bool = True,
    usage_poll: bool = True,
    lang: str | None = None,
    watch_pid: int | None = None,
    watch_pane: str | None = None,
    watch_socket: str | None = None,
) -> int:
    pricing = PricingTable.load()
    b_dir = brain_dir()
    l_dir = live_dir(create=True)
    resolved_lang = detect_locale(explicit=lang)
    state = TuiState(
        tab=max(1, min(4, tab)),
        pinned_conv_id=conversation_id if (pin and conversation_id) else None,
        color=color,
        lang=resolved_lang,
    )

    usage_lock = threading.Lock()
    usage_cache: dict[str, Any] = {"data": None, "dirty": False}
    stop_event = threading.Event()

    def _usage_worker() -> None:
        while not stop_event.is_set():
            data = poll_agy_usage(timeout=12.0)
            if data is not None:
                with usage_lock:
                    usage_cache["data"] = data
                    usage_cache["dirty"] = True
                try:
                    with UsageStore(db_path()) as bg_store:
                        bg_store.save_quota_snapshot("agy_usage", data)
                except Exception:
                    pass
            stop_event.wait(60.0)

    with UsageStore(db_path()) as store:
        store.sync_all_transcripts(b_dir, pricing)

        if as_json:
            snap = compute_dashboard_snapshot(
                store, l_dir, pinned_conv_id=state.pinned_conv_id, pricing=pricing, lang=state.lang
            )
            sys.stdout.write(json.dumps(snap, indent=2) + "\n")
            return 0

        if once:
            w, h = _terminal_size()
            if width is not None:
                w = width
            if height is not None:
                h = height
            snap = compute_dashboard_snapshot(
                store, l_dir, pinned_conv_id=state.pinned_conv_id, pricing=pricing, lang=state.lang
            )
            lines = render_frame(snap, w, h, state)
            sys.stdout.write("\n".join(lines) + "\n")
            return 0

        if usage_poll:
            worker = threading.Thread(target=_usage_worker, daemon=True)
            worker.start()

        resized = [False]
        quit_flag = [False]

        def _on_winch(signum: int, frame: Any) -> None:
            resized[0] = True

        def _on_term(signum: int, frame: Any) -> None:
            quit_flag[0] = True

        signal.signal(signal.SIGWINCH, _on_winch)
        signal.signal(signal.SIGINT, _on_term)
        signal.signal(signal.SIGTERM, _on_term)

        fd = sys.stdin.fileno() if sys.stdin.isatty() else -1
        old_termios = termios.tcgetattr(fd) if fd >= 0 else None

        try:
            if fd >= 0:
                tty.setcbreak(fd)
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h\x1b[2J")
            sys.stdout.flush()

            last_sync = 0.0
            saw_agy_in_pane = False
            if watch_pid is None and watch_pane:
                init_cmd = pane_current_command(watch_pane, tmux_socket=watch_socket) or ""
                saw_agy_in_pane = "agy" in init_cmd.lower()

            snap = compute_dashboard_snapshot(
                store, l_dir, pinned_conv_id=state.pinned_conv_id, pricing=pricing, lang=state.lang
            )

            while not quit_flag[0]:
                now = time.monotonic()
                with usage_lock:
                    usage_dirty = bool(usage_cache["dirty"])
                    u_fb = usage_cache["data"]
                    if usage_dirty:
                        usage_cache["dirty"] = False
                if usage_dirty or (now - last_sync >= max(0.25, interval)):
                    if should_auto_exit(watch_pid, watch_pane, watch_socket, saw_agy_in_pane):
                        quit_flag[0] = True
                        break
                    store.sync_all_transcripts(b_dir, pricing)
                    snap = compute_dashboard_snapshot(
                        store,
                        l_dir,
                        pinned_conv_id=state.pinned_conv_id,
                        usage_fallback=u_fb,
                        pricing=pricing,
                        lang=state.lang,
                    )
                    last_sync = now

                w, h = _terminal_size()
                if width is not None:
                    w = width
                if height is not None:
                    h = height
                lines = render_frame(snap, w, h, state)
                buf = ["\x1b[?2026h"]
                for r_idx, line in enumerate(lines, start=1):
                    buf.append(f"\x1b[{r_idx};1H{line}\x1b[K")
                buf.append("\x1b[?2026l")
                sys.stdout.write("".join(buf))
                sys.stdout.flush()
                resized[0] = False

                wait_time = max(0.05, min(0.25, interval))
                if fd >= 0:
                    try:
                        ready, _, _ = select.select([fd], [], [], wait_time)
                    except (InterruptedError, OSError):
                        ready = []
                    if ready:
                        raw = os.read(fd, 64).decode("utf-8", errors="ignore")
                        if "\x1b[<" in raw:
                            _handle_mouse_sgr(raw, w, state, snap)
                            continue
                        if raw == "\x1b":
                            quit_flag[0] = True
                            continue
                        if raw == "\x1b[A":
                            raw = "k"
                        elif raw == "\x1b[B":
                            raw = "j"
                        elif raw == "\x1b[C":
                            raw = "\t"
                        elif raw == "\x1b[D":
                            state.tab = 4 if state.tab == 1 else state.tab - 1
                            raw = ""
                        for ch in raw:
                            should_quit, force_sync = _handle_key(ch, state, snap)
                            if should_quit:
                                quit_flag[0] = True
                                break
                            if force_sync:
                                last_sync = 0.0
                else:
                    time.sleep(wait_time)
        finally:
            stop_event.set()
            if old_termios is not None and fd >= 0:
                try:
                    termios.tcsetattr(fd, termios.TCSADRAIN, old_termios)
                except termios.error:
                    pass
            sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Persistent terminal sidebar monitor for Antigravity CLI")
    parser.add_argument("--once", action="store_true", help="Render one frame to stdout and exit")
    parser.add_argument("--json", action="store_true", help="Print computed metrics as JSON and exit")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--conversation", default=None)
    parser.add_argument("--pin", action="store_true", help="Pin view to --conversation instead of AUTO follow")
    parser.add_argument("--tab", type=int, choices=(1, 2, 3, 4), default=1)
    parser.add_argument("--lang", default=None, help="UI language: en, pt-BR (ptbr), es, ja (jp), zh")
    parser.add_argument("--watch-pid", type=int, default=None, help="Auto-exit when this PID terminates")
    parser.add_argument("--watch-pane", default=None, help="Auto-exit when this tmux pane closes or leaves agy")
    parser.add_argument("--watch-socket", default=None, help="Optional tmux socket path for --watch-pane")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--no-usage-poll", action="store_true")
    args = parser.parse_args(argv)

    return run_tui(
        once=args.once,
        as_json=args.json,
        width=args.width,
        height=args.height,
        interval=args.interval,
        conversation_id=args.conversation,
        pin=args.pin,
        tab=args.tab,
        color=not args.no_color,
        usage_poll=not args.no_usage_poll,
        lang=args.lang,
        watch_pid=args.watch_pid,
        watch_pane=args.watch_pane,
        watch_socket=args.watch_socket,
    )


if __name__ == "__main__":
    raise SystemExit(main())
