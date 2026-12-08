"""Antigravity CLI statusLine bridge and compact 24-bit ANSI renderer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .ansi import (
    C_AMBER,
    C_BLUE,
    C_CYAN,
    C_GREEN,
    C_MUTED,
    C_PURPLE,
    C_RED,
    C_TEAL,
    C_WHITE,
    fg,
    fmt_duration,
    fmt_pct,
    fmt_tokens,
    fmt_usd,
    hbar,
    short_model,
    threshold_color,
)
from .i18n import get_translator
from .live import (
    extract_conversation_id,
    extract_model_name,
    normalize_quotas,
    write_live_snapshot,
)
from .paths import db_path, live_dir
from .store import UsageStore


def _state_dot(agent_state: str, color: bool) -> str:
    st = (agent_state or "idle").lower()
    if st in ("working", "tool_use", "running", "planning"):
        return fg(C_AMBER, "●", color=color)
    if st in ("reviewing", "initializing", "authenticating"):
        return fg(C_BLUE, "●", color=color)
    if st == "error":
        return fg(C_RED, "●", color=color)
    return fg(C_GREEN, "●", color=color)


def render_statusline(
    payload: dict[str, Any],
    session_totals: dict[str, Any] | None = None,
    style_name: str = "balanced",
    color: bool = True,
    lang: str | None = None,
) -> str:
    tr = get_translator(lang)
    model = short_model(extract_model_name(payload) or "agy", max_len=16)
    agent_state = str(payload.get("agent_state") or "idle")

    ctx = payload.get("context_window") if isinstance(payload.get("context_window"), dict) else {}
    ctx_pct_raw = ctx.get("used_percentage")
    ctx_used = ctx.get("used_tokens") or ctx.get("total_input_tokens")
    ctx_limit = ctx.get("context_window_size")

    ctx_pct: float | None = None
    if ctx_pct_raw is not None:
        try:
            ctx_pct = float(ctx_pct_raw)
        except (TypeError, ValueError):
            ctx_pct = None
    elif ctx_used and ctx_limit:
        try:
            ctx_pct = (float(ctx_used) / float(ctx_limit)) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            ctx_pct = None

    totals = session_totals or {}
    uncached = int(totals.get("uncached_input", 0) or 0)
    cache_read = int(totals.get("cache_read", 0) or 0)
    cost_usd = float(totals.get("cost_usd", 0.0) or 0.0)
    prompt_total = uncached + cache_read
    cache_pct = (cache_read / prompt_total * 100.0) if prompt_total > 0 else None

    quotas = [q for q in normalize_quotas(payload.get("quota")) if not q.disabled]
    tightest = quotas[0] if quotas else None

    sep = fg(C_MUTED, " │ ", color=color)
    parts: list[str] = [f"{_state_dot(agent_state, color)} {fg(C_WHITE, model, color=color)}"]

    if ctx_pct is not None:
        c_rgb = threshold_color(ctx_pct)
        if style_name == "full":
            bar = hbar(ctx_pct / 100.0, 6, fill_rgb=c_rgb, color=color)
            detail = f" {fmt_tokens(ctx_used)}/{fmt_tokens(ctx_limit)}" if (ctx_used and ctx_limit) else ""
            parts.append(f"{fg(C_MUTED, tr.t('status.ctx'), color=color)} {bar} {fg(c_rgb, fmt_pct(ctx_pct), color=color)}{detail}")
        else:
            parts.append(f"{fg(C_MUTED, tr.t('status.ctx'), color=color)} {fg(c_rgb, fmt_pct(ctx_pct), color=color)}")

    if cache_pct is not None and style_name != "compact":
        cache_rgb = C_TEAL if cache_pct >= 70.0 else (C_AMBER if cache_pct >= 40.0 else C_RED)
        parts.append(f"{fg(C_MUTED, tr.t('status.cache'), color=color)} {fg(cache_rgb, fmt_pct(cache_pct), color=color)}")

    if cost_usd > 0.0:
        parts.append(fg(C_PURPLE, fmt_usd(cost_usd), color=color))

    if tightest is not None:
        q_rgb = threshold_color(tightest.used_pct)
        reset_s = f" {fmt_duration(tightest.reset_in_seconds)}" if tightest.reset_in_seconds is not None else ""
        parts.append(
            f"{fg(C_MUTED, tr.t('status.quota'), color=color)} {fg(q_rgb, fmt_pct(tightest.remaining_pct), color=color)}"
            f"{fg(C_MUTED, reset_s, color=color)}"
        )

    return sep.join(parts)


def process_statusline(
    raw_stdin: str,
    live_directory: Path | None = None,
    store_path: Path | None = None,
    style_name: str = "balanced",
    color: bool = True,
    as_json: bool = False,
    lang: str | None = None,
) -> str:
    payload: dict[str, Any] = {}
    if raw_stdin.strip():
        try:
            parsed = json.loads(raw_stdin)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}

    if payload:
        try:
            write_live_snapshot(payload, directory=live_directory or live_dir(create=True))
        except OSError:
            pass

    conv_id = extract_conversation_id(payload)
    totals: dict[str, Any] | None = None
    try:
        target_db = store_path if store_path is not None else db_path(create_parent=True)
        with UsageStore(target_db) as store:
            if conv_id:
                store.upsert_session_meta(
                    conversation_id=conv_id,
                    workspace=str(payload.get("cwd") or ""),
                    model=extract_model_name(payload),
                    plan_tier=str(payload.get("plan_tier") or ""),
                    agent_state=str(payload.get("agent_state") or ""),
                )
                totals = store.quick_session_totals(conv_id)
            if isinstance(payload.get("quota"), dict) and payload.get("quota"):
                store.save_quota_snapshot("statusline", payload["quota"])
    except Exception:
        totals = None

    if as_json:
        return json.dumps(
            {
                "conversation_id": conv_id,
                "model": extract_model_name(payload),
                "agent_state": payload.get("agent_state", "idle"),
                "session_totals": totals or {},
                "quotas": [q.to_dict() for q in normalize_quotas(payload.get("quota"))],
            }
        )

    return render_statusline(payload, session_totals=totals, style_name=style_name, color=color, lang=lang)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Antigravity CLI statusLine bridge and renderer")
    parser.add_argument("--style", choices=("compact", "balanced", "full"), default="balanced")
    parser.add_argument("--lang", default=None)
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    raw = ""
    if not sys.stdin.isatty():
        try:
            raw = sys.stdin.read()
        except OSError:
            raw = ""

    output = process_statusline(
        raw_stdin=raw,
        style_name=args.style,
        color=not args.no_color,
        as_json=args.json,
        lang=args.lang,
    )
    sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
