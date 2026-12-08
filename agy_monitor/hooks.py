"""Lifecycle hook dispatcher for Antigravity CLI (fail-open, <5s)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .paths import data_dir, db_path
from .pricing import PricingTable
from .store import UsageStore
from .tmux_ctrl import parse_monitor_args, toggle_sidebar

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL | re.IGNORECASE)

_SLASH_MONITOR_RE = re.compile(
    r"^/(?:[a-z0-9_-]+:)?monitor(?:\s+(?P<args>(?:toggle|open|on|close|off|status|popup|left|right|width\s+\d+|tab\s+[1-4]|lang\s+[a-z0-9_-]+)(?:\s+(?:toggle|open|on|close|off|status|popup|left|right|width\s+\d+|tab\s+[1-4]|lang\s+[a-z0-9_-]+))*))?$",
    re.IGNORECASE,
)


def extract_monitor_command(last_input: str) -> str | None:
    """Return raw args string if last_input is a direct /monitor command, else None."""
    text = (last_input or "").strip()
    if not text:
        return None

    req_match = _USER_REQUEST_RE.search(text)
    if req_match is not None:
        text = req_match.group(1).strip()

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None

    m = _SLASH_MONITOR_RE.match(lines[0])
    if m is None:
        return None

    # Allow trailing metadata/skill XML blocks appended by the CLI, but reject normal multi-line prose.
    if len(lines) > 1 and not lines[1].startswith("<"):
        return None

    return m.group("args") or ""


def _write_debug_log(environ: dict[str, str] | Any, record: dict[str, Any]) -> None:
    if environ.get("AGY_MONITOR_HOOK_DEBUG") != "1":
        return
    try:
        log_path = data_dir(create=True) / "hook_debug.log"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def handle_hook_payload(
    payload: dict[str, Any],
    store_path: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    environ = env if env is not None else os.environ
    event = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or "")
    transcript_raw = str(payload.get("transcriptPath") or "")
    model_name = str(payload.get("modelName") or "")
    cwd = str(payload.get("cwd") or "")
    last_input = str(payload.get("lastUserInput") or "")
    invocation_num = int(payload.get("invocationNum") or 0)

    now = time.time()
    pricing = PricingTable.load()
    target_db = store_path if store_path is not None else db_path(create_parent=True)

    cmd_args = (
        extract_monitor_command(last_input)
        if (
            event == "PreInvocation"
            and invocation_num == 0
            and environ.get("AGY_MONITOR_INTERCEPT_SLASH", "1") != "0"
        )
        else None
    )
    is_slash_monitor = cmd_args is not None

    if event == "SessionStart" or event == "Stop" or is_slash_monitor:
        hook_agent_state = "idle"
    elif event in ("PreInvocation", "PostInvocation"):
        hook_agent_state = "working"
    else:
        hook_agent_state = ""

    with UsageStore(target_db) as store:
        if conv_id:
            store.upsert_session_meta(
                conversation_id=conv_id,
                workspace=cwd,
                model=model_name,
                agent_state=hook_agent_state or None,
                transcript_path=transcript_raw,
                seen_at=now,
            )

        if transcript_raw and conv_id:
            t_path = Path(transcript_raw)
            if t_path.is_file():
                store.sync_transcript(conv_id, t_path, pricing, workspace=cwd or None)

        if event == "PreInvocation":
            if is_slash_monitor:
                action, width, side, tab, lang = parse_monitor_args(cmd_args or "")
                res = toggle_sidebar(
                    action=action,
                    width=width,
                    side=side,
                    conversation_id=conv_id or None,
                    tab=tab,
                    lang=lang,
                    env=environ,
                )
                _write_debug_log(
                    environ,
                    {
                        "ts": now,
                        "event": event,
                        "invocationNum": invocation_num,
                        "input_head": last_input[:120],
                        "matched": True,
                        "result": res.message,
                    },
                )
                return {
                    "terminationBehavior": "terminate",
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": f"agy-monitor: {res.message}",
                            }
                        }
                    ],
                }

            _write_debug_log(
                environ,
                {
                    "ts": now,
                    "event": event,
                    "invocationNum": invocation_num,
                    "input_head": last_input[:120],
                    "matched": False,
                },
            )
            if conv_id:
                store.record_turn_start(
                    conversation_id=conv_id,
                    started_at=now,
                    invocation_num=invocation_num,
                    model=model_name,
                )

        elif event in ("PostInvocation", "Stop"):
            if conv_id:
                store.consume_turn_duration(conv_id, finished_at=now)

    return {}


def main() -> int:
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        response = handle_hook_payload(payload)
    except Exception:
        response = {}

    sys.stdout.write(json.dumps(response) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
