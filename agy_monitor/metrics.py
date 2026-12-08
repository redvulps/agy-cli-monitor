"""Aggregators computing dashboard snapshots from SQLite + live statusLine state."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .i18n import get_translator
from .live import (
    extract_conversation_id,
    extract_model_name,
    normalize_quotas,
    read_live_snapshot,
)
from .pricing import PricingTable
from .store import UsageStore


def _model_rows(store: UsageStore, conversation_id: str | None = None) -> list[dict[str, Any]]:
    if conversation_id:
        rows = store.conn.execute(
            "SELECT model, COUNT(*) AS steps, SUM(uncached_input) AS uncached_input, "
            "SUM(cache_read) AS cache_read, SUM(output_tokens) AS output_tokens, "
            "SUM(cost_usd) AS cost_usd, SUM(cache_savings_usd) AS cache_savings_usd "
            "FROM steps WHERE conversation_id = ? GROUP BY model ORDER BY cost_usd DESC",
            (conversation_id,),
        ).fetchall()
    else:
        rows = store.conn.execute(
            "SELECT model, COUNT(*) AS steps, SUM(uncached_input) AS uncached_input, "
            "SUM(cache_read) AS cache_read, SUM(output_tokens) AS output_tokens, "
            "SUM(cost_usd) AS cost_usd, SUM(cache_savings_usd) AS cache_savings_usd "
            "FROM steps GROUP BY model ORDER BY cost_usd DESC"
        ).fetchall()

    total_cost = sum(float(r["cost_usd"] or 0.0) for r in rows)
    result: list[dict[str, Any]] = []
    for r in rows:
        u_in = int(r["uncached_input"] or 0)
        c_read = int(r["cache_read"] or 0)
        out = int(r["output_tokens"] or 0)
        cost = float(r["cost_usd"] or 0.0)
        denom = u_in + c_read
        cache_hit = (c_read / denom * 100.0) if denom > 0 else 0.0
        share = (cost / total_cost * 100.0) if total_cost > 0 else 0.0
        result.append(
            {
                "model": str(r["model"] or "unknown"),
                "steps": int(r["steps"] or 0),
                "uncached_input": u_in,
                "cache_read": c_read,
                "output_tokens": out,
                "cache_hit_pct": cache_hit,
                "cost_usd": cost,
                "cache_savings_usd": float(r["cache_savings_usd"] or 0.0),
                "share_pct": share,
            }
        )
    return result


def compute_dashboard_snapshot(
    store: UsageStore,
    live_dir: Path | None = None,
    pinned_conv_id: str | None = None,
    history_days: int = 30,
    usage_fallback: dict[str, Any] | None = None,
    now_ts: float | None = None,
    pricing: PricingTable | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    now = now_ts if now_ts is not None else time.time()
    price_table = pricing if pricing is not None else PricingTable.load()
    tr = get_translator(lang)

    live_snap = read_live_snapshot(directory=live_dir, conversation_id=pinned_conv_id)
    live_payload = live_snap["payload"] if live_snap else {}
    live_updated = float(live_snap.get("updated_at", 0.0)) if live_snap else 0.0
    is_live = bool(live_snap and (now - live_updated) <= 900.0)

    active_conv_id = pinned_conv_id or ""
    if not active_conv_id and is_live:
        active_conv_id = extract_conversation_id(live_payload)

    if not active_conv_id:
        latest_sess = store.conn.execute(
            "SELECT conversation_id FROM sessions ORDER BY last_seen DESC LIMIT 1"
        ).fetchone()
        if latest_sess is not None:
            active_conv_id = str(latest_sess["conversation_id"])

    if active_conv_id and not live_snap:
        live_snap = read_live_snapshot(directory=live_dir, conversation_id=active_conv_id)
        if live_snap:
            live_payload = live_snap["payload"]
            live_updated = float(live_snap.get("updated_at", 0.0))
            is_live = (now - live_updated) <= 900.0

    sess_row = (
        store.conn.execute(
            "SELECT * FROM sessions WHERE conversation_id = ?",
            (active_conv_id,),
        ).fetchone()
        if active_conv_id
        else None
    )

    step_rows = (
        store.conn.execute(
            "SELECT step_index, created_at, model, uncached_input, cache_read, output_tokens, "
            "total_prompt, cost_usd, cache_savings_usd, cost_estimated, tool_count, has_subagent, "
            "compaction, duration_s FROM steps WHERE conversation_id = ? ORDER BY step_index ASC",
            (active_conv_id,),
        ).fetchall()
        if active_conv_id
        else []
    )

    uncached_total = sum(int(r["uncached_input"]) for r in step_rows)
    cache_total = sum(int(r["cache_read"]) for r in step_rows)
    output_total = sum(int(r["output_tokens"]) for r in step_rows)
    total_tokens = uncached_total + cache_total + output_total
    prompt_total = uncached_total + cache_total
    cache_hit_pct = (cache_total / prompt_total * 100.0) if prompt_total > 0 else 0.0
    cost_usd = sum(float(r["cost_usd"]) for r in step_rows)
    cache_savings_usd = sum(float(r["cache_savings_usd"]) for r in step_rows)
    cost_estimated = any(int(r["cost_estimated"]) == 1 for r in step_rows)
    compactions = sum(int(r["compaction"]) for r in step_rows)
    subagent_calls = sum(int(r["has_subagent"]) for r in step_rows)

    # Burn rate: prefer rolling 15-minute window, fallback to full session span.
    window_start = now - 900.0
    recent_window = [r for r in step_rows if float(r["created_at"]) >= window_start]
    burn_rows = recent_window if len(recent_window) >= 2 else step_rows
    burn_usd_hr = 0.0
    burn_tok_min = 0.0
    if burn_rows:
        t0 = float(burn_rows[0]["created_at"])
        t1 = max(float(burn_rows[-1]["created_at"]), now if recent_window else float(burn_rows[-1]["created_at"]))
        elapsed_s = max(60.0, t1 - t0)
        b_cost = sum(float(r["cost_usd"]) for r in burn_rows)
        b_toks = sum(int(r["uncached_input"]) + int(r["output_tokens"]) for r in burn_rows)
        burn_usd_hr = b_cost / (elapsed_s / 3600.0)
        burn_tok_min = b_toks / (elapsed_s / 60.0)

    # Average TPS from steps that have hook-measured duration_s
    tps_out = 0
    tps_dur = 0.0
    for r in step_rows:
        dur = r["duration_s"]
        if dur is not None and float(dur) > 0.05:
            tps_out += int(r["output_tokens"])
            tps_dur += float(dur)
    avg_tps = (tps_out / tps_dur) if tps_dur > 0.0 else None

    active_model = (
        extract_model_name(live_payload)
        or (str(step_rows[-1]["model"]) if step_rows else "")
        or (str(sess_row["last_model"]) if sess_row else "")
        or "unknown"
    )

    if not is_live and sess_row is not None:
        is_live = (now - float(sess_row["last_seen"])) <= 900.0

    # Live context window vs model table fallback (no statusLine required)
    ctx_obj = live_payload.get("context_window") if isinstance(live_payload.get("context_window"), dict) else {}
    ctx_used = ctx_obj.get("used_tokens") or ctx_obj.get("total_input_tokens")
    ctx_limit = ctx_obj.get("context_window_size")
    ctx_pct = ctx_obj.get("used_percentage")

    last_prompt = int(step_rows[-1]["total_prompt"]) if step_rows else 0
    context_used = int(ctx_used) if ctx_used is not None else last_prompt
    context_estimated = not bool(ctx_limit)
    if ctx_limit:
        context_limit = int(ctx_limit)
    elif active_model != "unknown" or context_used > 0:
        context_limit = price_table.resolve(active_model).context_window
    else:
        context_limit = 0

    if ctx_pct is not None:
        context_pct = max(0.0, min(100.0, float(ctx_pct)))
    elif context_limit > 0:
        context_pct = max(0.0, min(100.0, context_used / context_limit * 100.0))
    else:
        context_pct = 0.0

    raw_state = (
        str(live_payload.get("agent_state") or "")
        or (str(sess_row["agent_state"]) if sess_row else "")
    )
    if raw_state == "working" and sess_row is not None and not live_payload:
        if (now - float(sess_row["last_seen"])) > 180.0:
            raw_state = "idle"
    agent_state = raw_state or "idle"
    workspace = (
        str(live_payload.get("cwd") or "")
        or (str(sess_row["workspace"]) if sess_row else "")
    )
    plan_tier = (
        str(live_payload.get("plan_tier") or "")
        or (str(sess_row["plan_tier"]) if sess_row else "")
    )

    # Quotas: live statusLine -> usage_fallback -> stored quota snapshot
    quotas = normalize_quotas(live_payload.get("quota"))
    if not quotas and usage_fallback:
        quotas = normalize_quotas(usage_fallback)
    if not quotas:
        stored_q = store.latest_quota_snapshot()
        if stored_q:
            quotas = normalize_quotas(stored_q["payload"])

    # Recent steps (newest first, up to 50)
    recent_steps: list[dict[str, Any]] = []
    for r in reversed(step_rows[-50:]):
        u_in = int(r["uncached_input"])
        c_rd = int(r["cache_read"])
        denom = u_in + c_rd
        recent_steps.append(
            {
                "step_index": int(r["step_index"]),
                "created_at": float(r["created_at"]),
                "model": str(r["model"]),
                "uncached_input": u_in,
                "cache_read": c_rd,
                "output_tokens": int(r["output_tokens"]),
                "total_prompt": int(r["total_prompt"]),
                "cache_hit_pct": (c_rd / denom * 100.0) if denom > 0 else 0.0,
                "cost_usd": float(r["cost_usd"]),
                "tool_count": int(r["tool_count"]),
                "has_subagent": bool(r["has_subagent"]),
                "compaction": bool(r["compaction"]),
                "duration_s": float(r["duration_s"]) if r["duration_s"] is not None else None,
            }
        )

    # Multi-day history
    now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
    today_str = now_dt.strftime("%Y-%m-%d")
    start_7d = (now_dt - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start_30d = (now_dt - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start_today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    totals_all = store.conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) AS cost, "
        "COALESCE(SUM(uncached_input + cache_read + output_tokens), 0) AS tokens FROM steps"
    ).fetchone()
    totals_today = store.conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) AS cost, "
        "COALESCE(SUM(uncached_input + cache_read + output_tokens), 0) AS tokens "
        "FROM steps WHERE created_at >= ?",
        (start_today,),
    ).fetchone()
    totals_7d = store.conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) AS cost FROM steps WHERE created_at >= ?",
        (start_7d,),
    ).fetchone()
    totals_30d = store.conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) AS cost FROM steps WHERE created_at >= ?",
        (start_30d,),
    ).fetchone()

    day_cutoff = (now_dt - timedelta(days=max(1, history_days) - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    daily_rows = store.conn.execute(
        "SELECT strftime('%Y-%m-%d', created_at, 'unixepoch') AS day, "
        "SUM(cost_usd) AS cost_usd, "
        "SUM(uncached_input) AS uncached_input, "
        "SUM(cache_read) AS cache_read, "
        "SUM(output_tokens) AS output_tokens, "
        "COUNT(DISTINCT conversation_id) AS sessions "
        "FROM steps WHERE created_at >= ? GROUP BY day ORDER BY day ASC",
        (day_cutoff.timestamp(),),
    ).fetchall()
    by_day = {str(r["day"]): r for r in daily_rows}
    daily_series: list[dict[str, Any]] = []
    for i in range(max(1, history_days)):
        d_str = (day_cutoff + timedelta(days=i)).strftime("%Y-%m-%d")
        row = by_day.get(d_str)
        if row is None:
            daily_series.append(
                {
                    "date": d_str,
                    "cost_usd": 0.0,
                    "tokens": 0,
                    "cache_hit_pct": 0.0,
                    "sessions": 0,
                }
            )
        else:
            u_in = int(row["uncached_input"] or 0)
            c_rd = int(row["cache_read"] or 0)
            out = int(row["output_tokens"] or 0)
            denom = u_in + c_rd
            daily_series.append(
                {
                    "date": d_str,
                    "cost_usd": float(row["cost_usd"] or 0.0),
                    "tokens": u_in + c_rd + out,
                    "cache_hit_pct": (c_rd / denom * 100.0) if denom > 0 else 0.0,
                    "sessions": int(row["sessions"] or 0),
                }
            )

    top_sess_rows = store.conn.execute(
        "SELECT s.conversation_id, s.workspace, s.last_model, s.last_seen, "
        "COUNT(st.step_index) AS steps, COALESCE(SUM(st.cost_usd), 0.0) AS cost_usd, "
        "COALESCE(SUM(st.uncached_input + st.cache_read + st.output_tokens), 0) AS tokens "
        "FROM sessions s LEFT JOIN steps st ON s.conversation_id = st.conversation_id "
        "GROUP BY s.conversation_id ORDER BY s.last_seen DESC LIMIT 15"
    ).fetchall()
    top_sessions = [
        {
            "conversation_id": str(r["conversation_id"]),
            "workspace": str(r["workspace"] or ""),
            "model": str(r["last_model"] or "unknown"),
            "last_seen": float(r["last_seen"] or 0.0),
            "steps": int(r["steps"] or 0),
            "cost_usd": float(r["cost_usd"] or 0.0),
            "tokens": int(r["tokens"] or 0),
        }
        for r in top_sess_rows
    ]

    # Structured + localized alerts
    alert_items: list[dict[str, Any]] = []
    if context_pct >= 80.0:
        alert_items.append({"code": "alert.high_context", "params": {"pct": f"{context_pct:.0f}"}})
    if len(step_rows) >= 3 and prompt_total > 0 and cache_hit_pct < 50.0:
        alert_items.append({"code": "alert.low_cache", "params": {"pct": f"{cache_hit_pct:.0f}"}})
    if compactions > 0:
        alert_items.append({"code": "alert.compaction", "params": {"n": compactions}})
    for q in quotas:
        if not q.disabled and q.remaining_pct <= 20.0:
            alert_items.append(
                {
                    "code": "alert.low_quota",
                    "params": {"name": q.name, "pct": f"{q.remaining_pct:.0f}"},
                }
            )
            break
    alerts = [tr.t(item["code"], **item["params"]) for item in alert_items]

    return {
        "generated_at": now,
        "today": today_str,
        "active_session": {
            "conversation_id": active_conv_id,
            "workspace": workspace,
            "model": active_model,
            "agent_state": agent_state,
            "plan_tier": plan_tier,
            "is_live": is_live,
            "context_used": context_used,
            "context_limit": context_limit,
            "context_pct": context_pct,
            "context_estimated": context_estimated,
            "uncached_input": uncached_total,
            "cache_read": cache_total,
            "output_tokens": output_total,
            "total_tokens": total_tokens,
            "cache_hit_pct": cache_hit_pct,
            "cost_usd": cost_usd,
            "cache_savings_usd": cache_savings_usd,
            "cost_estimated": cost_estimated,
            "steps_count": len(step_rows),
            "user_turns": int(sess_row["user_turns"]) if sess_row else 0,
            "compactions": compactions,
            "subagent_calls": subagent_calls,
            "burn_rate_usd_hr": burn_usd_hr,
            "burn_rate_tok_min": burn_tok_min,
            "avg_tps": avg_tps,
            "step_costs": [float(r["cost_usd"]) for r in step_rows[-80:]],
            "step_tokens": [int(r["uncached_input"]) + int(r["output_tokens"]) for r in step_rows[-80:]],
        },
        "quotas": [q.to_dict() for q in quotas],
        "recent_steps": recent_steps,
        "models_session": _model_rows(store, active_conv_id) if active_conv_id else [],
        "models_all": _model_rows(store, None),
        "history": {
            "today_cost": float(totals_today["cost"] or 0.0),
            "today_tokens": int(totals_today["tokens"] or 0),
            "week_cost": float(totals_7d["cost"] or 0.0),
            "month_cost": float(totals_30d["cost"] or 0.0),
            "all_time_cost": float(totals_all["cost"] or 0.0),
            "all_time_tokens": int(totals_all["tokens"] or 0),
            "daily_series": daily_series,
            "top_sessions": top_sessions,
        },
        "alerts": alerts,
        "alert_items": alert_items,
    }
