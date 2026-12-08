"""Incremental parser for Antigravity CLI transcript.jsonl files."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ParsedStep:
    step_index: int
    created_at: float
    model: str
    uncached_input: int
    cache_read: int
    output_tokens: int
    total_prompt: int
    tool_count: int
    has_subagent: bool
    is_user_input: bool = False


def parse_timestamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
    return datetime.now(timezone.utc).timestamp()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def parse_line(raw_line: str) -> ParsedStep | None:
    line = raw_line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None

    step_type = str(obj.get("type") or "")
    step_index = _safe_int(obj.get("step_index"), default=0)
    created_at = parse_timestamp(obj.get("created_at"))

    if step_type == "USER_INPUT":
        return ParsedStep(
            step_index=step_index,
            created_at=created_at,
            model="",
            uncached_input=0,
            cache_read=0,
            output_tokens=0,
            total_prompt=0,
            tool_count=0,
            has_subagent=False,
            is_user_input=True,
        )

    has_token_fields = (
        step_type == "PLANNER_RESPONSE"
        or "input_tokens" in obj
        or "output_tokens" in obj
        or "cache_read_tokens" in obj
    )
    if not has_token_fields:
        return None

    # Verified empirically on real Antigravity transcript.jsonl:
    # input_tokens is already uncached fresh input; total prompt = input_tokens + cache_read_tokens.
    uncached_input = _safe_int(obj.get("input_tokens"))
    cache_read = _safe_int(obj.get("cache_read_tokens"))
    output_tokens = _safe_int(obj.get("output_tokens"))
    total_prompt = uncached_input + cache_read

    model = str(obj.get("model") or "unknown")
    tool_calls = obj.get("tool_calls")
    tool_count = 0
    has_subagent = False
    if isinstance(tool_calls, list):
        tool_count = len(tool_calls)
        for tc in tool_calls:
            if isinstance(tc, dict) and str(tc.get("name") or "") == "invoke_subagent":
                has_subagent = True
                break

    return ParsedStep(
        step_index=step_index,
        created_at=created_at,
        model=model,
        uncached_input=uncached_input,
        cache_read=cache_read,
        output_tokens=output_tokens,
        total_prompt=total_prompt,
        tool_count=tool_count,
        has_subagent=has_subagent,
        is_user_input=False,
    )


def read_transcript_incremental(
    path: Path,
    byte_offset: int = 0,
) -> tuple[list[ParsedStep], int, bool]:
    """Read only complete newline-terminated lines from byte_offset.

    Returns (steps, new_offset, truncated).
    """
    if not path.is_file():
        return [], 0, False

    try:
        size = path.stat().st_size
    except OSError:
        return [], byte_offset, False

    truncated = False
    offset = max(0, int(byte_offset))
    if size < offset:
        offset = 0
        truncated = True

    if size == offset:
        return [], offset, truncated

    steps: list[ParsedStep] = []
    new_offset = offset
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            while True:
                line_bytes = fh.readline()
                if not line_bytes:
                    break
                if not line_bytes.endswith(b"\n"):
                    # Incomplete line mid-write; stop without advancing offset past it.
                    break
                new_offset += len(line_bytes)
                text = line_bytes.decode("utf-8", errors="replace")
                parsed = parse_line(text)
                if parsed is not None:
                    steps.append(parsed)
    except OSError:
        return steps, new_offset, truncated

    return steps, new_offset, truncated
