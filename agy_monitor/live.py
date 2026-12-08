"""Atomic live-state bridge (statusLine -> sidebar) and quota normalization."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import live_dir as default_live_dir
from .paths import sanitize_id


@dataclass(frozen=True)
class QuotaBucket:
    name: str
    remaining_pct: float
    used_pct: float
    reset_in_seconds: int | None
    reset_time: str
    disabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_conversation_id(payload: dict[str, Any]) -> str:
    for key in ("conversation_id", "conversationId", "session_id", "sessionId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_model_name(payload: dict[str, Any]) -> str:
    raw = payload.get("model")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, dict):
        for key in ("id", "display_name", "name"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    content = json.dumps(data, separators=(",", ":"))
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def write_live_snapshot(payload: dict[str, Any], directory: Path | None = None) -> Path:
    base = directory if directory is not None else default_live_dir(create=True)
    envelope = {
        "updated_at": time.time(),
        "payload": payload,
    }
    latest = base / "latest.json"
    _atomic_write_json(latest, envelope)

    conv_id = extract_conversation_id(payload)
    if conv_id:
        session_file = base / f"{sanitize_id(conv_id)}.json"
        _atomic_write_json(session_file, envelope)
        return session_file
    return latest


def read_live_snapshot(
    directory: Path | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any] | None:
    base = directory if directory is not None else default_live_dir(create=False)
    if not base.is_dir():
        return None

    candidates: list[Path] = []
    if conversation_id:
        candidates.append(base / f"{sanitize_id(conversation_id)}.json")
    else:
        candidates.append(base / "latest.json")

    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("payload"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            continue
    return None


def _seconds_until(reset_time: str) -> int | None:
    if not reset_time:
        return None
    text = reset_time.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        # Sentinel 1970-01-01T00:00:00Z indicates full/unused quota with no active reset timer.
        if ts <= 86_400.0:
            return None
        delta = ts - time.time()
        return max(0, int(round(delta)))
    except ValueError:
        return None


def _format_group_bucket_label(group_name: str, bucket: dict[str, Any]) -> str:
    g_low = (group_name or "").strip().lower()
    if "gemini" in g_low:
        prefix = "Gemini"
    elif "claude" in g_low and "gpt" in g_low:
        prefix = "Cl/GPT"
    elif "claude" in g_low:
        prefix = "Claude"
    elif "gpt" in g_low:
        prefix = "GPT"
    else:
        first = (group_name or "").strip().split(" ", 1)[0]
        prefix = first[:8] if first else "Quota"

    win = str(bucket.get("window") or "").strip().lower()
    if win == "weekly":
        suffix = "7d"
    elif win:
        suffix = win
    else:
        bid = str(bucket.get("id") or "")
        suffix = "7d" if "weekly" in bid else ("5h" if "5h" in bid else bid[:6])
    return f"{prefix} {suffix}".strip()


def _parse_single_bucket(
    name: str,
    item: dict[str, Any],
    override_label: str | None = None,
) -> QuotaBucket | None:
    disabled = bool(item.get("disabled", False))
    rem_pct: float | None = None

    if "remaining_fraction" in item and item["remaining_fraction"] is not None:
        try:
            rem_pct = float(item["remaining_fraction"]) * 100.0
        except (TypeError, ValueError):
            rem_pct = None
    elif "remainingFraction" in item and item["remainingFraction"] is not None:
        try:
            rem_pct = float(item["remainingFraction"]) * 100.0
        except (TypeError, ValueError):
            rem_pct = None
    elif "remaining_percentage" in item and item["remaining_percentage"] is not None:
        try:
            rem_pct = float(item["remaining_percentage"])
        except (TypeError, ValueError):
            rem_pct = None
    elif "used_percentage" in item and item["used_percentage"] is not None:
        try:
            rem_pct = 100.0 - float(item["used_percentage"])
        except (TypeError, ValueError):
            rem_pct = None

    if rem_pct is None:
        return None

    rem_pct = max(0.0, min(100.0, rem_pct))
    used_pct = max(0.0, min(100.0, 100.0 - rem_pct))

    reset_time = str(item.get("reset_time") or item.get("resetTime") or "")
    reset_secs_raw = item.get("reset_in_seconds")
    if reset_secs_raw is None:
        reset_secs_raw = item.get("resetInSeconds")

    reset_secs: int | None = None
    if reset_secs_raw is not None:
        try:
            reset_secs = max(0, int(round(float(reset_secs_raw))))
        except (TypeError, ValueError):
            reset_secs = None
    if reset_secs is None and reset_time:
        reset_secs = _seconds_until(reset_time)

    label = override_label or str(item.get("label") or item.get("name") or item.get("id") or name or "quota")
    return QuotaBucket(
        name=label,
        remaining_pct=rem_pct,
        used_pct=used_pct,
        reset_in_seconds=reset_secs,
        reset_time=reset_time,
        disabled=disabled,
    )


def _extract_groups(obj: dict[str, Any]) -> list[dict[str, Any]] | None:
    cmd = obj.get("command")
    if isinstance(cmd, dict):
        data = cmd.get("data")
        if isinstance(data, dict) and isinstance(data.get("groups"), list):
            return data["groups"]
    data = obj.get("data")
    if isinstance(data, dict) and isinstance(data.get("groups"), list):
        return data["groups"]
    if isinstance(obj.get("groups"), list):
        return obj["groups"]
    return None


def normalize_quotas(quota_obj: Any) -> list[QuotaBucket]:
    """Defensively normalize quota structures from statusLine or `agy usage --json`."""
    buckets: list[QuotaBucket] = []
    if quota_obj is None:
        return buckets

    if isinstance(quota_obj, dict):
        groups = _extract_groups(quota_obj)
        if groups is not None:
            win_order = {"5h": 0, "weekly": 1}
            for grp in groups:
                if not isinstance(grp, dict):
                    continue
                g_name = str(grp.get("name") or "")
                raw_buckets = grp.get("buckets")
                if not isinstance(raw_buckets, list):
                    continue
                sorted_raw = sorted(
                    [b for b in raw_buckets if isinstance(b, dict)],
                    key=lambda b: (win_order.get(str(b.get("window") or "").lower(), 9), str(b.get("id") or "")),
                )
                for b_dict in sorted_raw:
                    lbl = _format_group_bucket_label(g_name, b_dict)
                    parsed = _parse_single_bucket(lbl, b_dict, override_label=lbl)
                    if parsed is not None:
                        buckets.append(parsed)
            return buckets

        # Single-bucket dict directly
        direct = _parse_single_bucket(str(quota_obj.get("name") or "quota"), quota_obj)
        if direct is not None:
            return [direct]

        # Wrapper keys commonly returned by CLI JSON outputs
        for wrapper_key in ("buckets", "quotas", "quota", "models", "limits"):
            nested = quota_obj.get(wrapper_key)
            if isinstance(nested, (dict, list)):
                found = normalize_quotas(nested)
                if found:
                    return found

        for key, val in quota_obj.items():
            if isinstance(val, dict):
                b = _parse_single_bucket(str(key), val)
                if b is not None:
                    buckets.append(b)
    elif isinstance(quota_obj, list):
        for idx, val in enumerate(quota_obj):
            if isinstance(val, dict):
                b = _parse_single_bucket(f"bucket-{idx + 1}", val)
                if b is not None:
                    buckets.append(b)

    buckets.sort(key=lambda b: (b.disabled, b.remaining_pct, b.name))
    return buckets


def _resolve_agy_binary() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "agy"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def poll_agy_usage(timeout: float = 12.0) -> dict[str, Any] | None:
    """Optionally poll `agy usage --json`; returns None cleanly on any failure."""
    agy_bin = _resolve_agy_binary()
    if not agy_bin:
        return None
    try:
        proc = subprocess.run(
            [agy_bin, "--log-file", os.devnull, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        parsed = json.loads(proc.stdout)
        return parsed if isinstance(parsed, dict) else {"buckets": parsed}
    except json.JSONDecodeError:
        return None
