"""SQLite (WAL) persistent store for sessions, steps, timings, and quotas."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .paths import brain_dir as default_brain_dir
from .paths import db_path as default_db_path
from .paths import discover_transcripts
from .pricing import PricingTable
from .transcript import read_transcript_incremental

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    conversation_id TEXT PRIMARY KEY,
    workspace TEXT DEFAULT '',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    last_model TEXT DEFAULT '',
    plan_tier TEXT DEFAULT '',
    agent_state TEXT DEFAULT '',
    transcript_path TEXT DEFAULT '',
    user_turns INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS steps (
    conversation_id TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    created_at REAL NOT NULL,
    model TEXT NOT NULL,
    uncached_input INTEGER NOT NULL,
    cache_read INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    total_prompt INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    cache_savings_usd REAL NOT NULL,
    cost_estimated INTEGER NOT NULL DEFAULT 0,
    tool_count INTEGER NOT NULL DEFAULT 0,
    has_subagent INTEGER NOT NULL DEFAULT 0,
    compaction INTEGER NOT NULL DEFAULT 0,
    duration_s REAL,
    PRIMARY KEY (conversation_id, step_index)
);

CREATE INDEX IF NOT EXISTS idx_steps_created_at ON steps(created_at);
CREATE INDEX IF NOT EXISTS idx_steps_model ON steps(model);

CREATE TABLE IF NOT EXISTS file_offsets (
    path TEXT PRIMARY KEY,
    byte_offset INTEGER NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS turn_starts (
    conversation_id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    invocation_num INTEGER NOT NULL DEFAULT 0,
    model TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS quota_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at REAL NOT NULL,
    source TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""


def is_compaction(prev_prompt: int | None, curr_prompt: int) -> bool:
    if prev_prompt is None or prev_prompt < 15_000:
        return False
    return curr_prompt < prev_prompt * 0.72 and (prev_prompt - curr_prompt) >= 10_000


class UsageStore:
    """Thread- and multi-process-safe SQLite store in WAL mode."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else default_db_path(create_parent=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=3.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=3000;")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "UsageStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def upsert_session_meta(
        self,
        conversation_id: str,
        workspace: str | None = None,
        model: str | None = None,
        plan_tier: str | None = None,
        agent_state: str | None = None,
        transcript_path: str | None = None,
        seen_at: float | None = None,
    ) -> None:
        if not conversation_id:
            return
        now = seen_at if seen_at is not None else time.time()
        with self._conn:
            row = self._conn.execute(
                "SELECT workspace, last_model, plan_tier, agent_state, transcript_path, first_seen, last_seen "
                "FROM sessions WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO sessions (conversation_id, workspace, first_seen, last_seen, last_model, "
                    "plan_tier, agent_state, transcript_path, user_turns) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (
                        conversation_id,
                        workspace or "",
                        now,
                        now,
                        model or "",
                        plan_tier or "",
                        agent_state or "",
                        transcript_path or "",
                    ),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET workspace = ?, first_seen = ?, last_seen = ?, last_model = ?, "
                    "plan_tier = ?, agent_state = ?, transcript_path = ? WHERE conversation_id = ?",
                    (
                        workspace if workspace else row["workspace"],
                        min(float(row["first_seen"]), now),
                        max(float(row["last_seen"]), now),
                        model if model else row["last_model"],
                        plan_tier if plan_tier else row["plan_tier"],
                        agent_state if agent_state else row["agent_state"],
                        transcript_path if transcript_path else row["transcript_path"],
                        conversation_id,
                    ),
                )

    def sync_transcript(
        self,
        conversation_id: str,
        path: Path,
        pricing: PricingTable,
        workspace: str | None = None,
    ) -> int:
        """Incrementally ingest newly appended lines from transcript.jsonl."""
        if not conversation_id or not path.is_file():
            return 0
        try:
            st = path.stat()
        except OSError:
            return 0

        path_str = str(path.resolve())
        offset_row = self._conn.execute(
            "SELECT byte_offset, mtime, size FROM file_offsets WHERE path = ?",
            (path_str,),
        ).fetchone()
        if offset_row is not None:
            if (
                int(offset_row["size"]) == st.st_size
                and abs(float(offset_row["mtime"]) - st.st_mtime) < 1e-6
            ):
                return 0
            start_offset = int(offset_row["byte_offset"])
        else:
            start_offset = 0

        parsed_steps, new_offset, truncated = read_transcript_incremental(path, byte_offset=start_offset)

        with self._conn:
            if truncated:
                self._conn.execute("DELETE FROM steps WHERE conversation_id = ?", (conversation_id,))
                self._conn.execute(
                    "UPDATE sessions SET user_turns = 0 WHERE conversation_id = ?",
                    (conversation_id,),
                )

            prev_row = self._conn.execute(
                "SELECT total_prompt FROM steps WHERE conversation_id = ? "
                "ORDER BY step_index DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            prev_prompt: int | None = int(prev_row["total_prompt"]) if prev_row is not None else None

            inserted = 0
            user_turns_delta = 0
            first_ts: float | None = None
            last_ts: float | None = None
            last_model: str = ""

            for step in parsed_steps:
                if first_ts is None or step.created_at < first_ts:
                    first_ts = step.created_at
                if last_ts is None or step.created_at > last_ts:
                    last_ts = step.created_at

                if step.is_user_input:
                    user_turns_delta += 1
                    continue

                cost_usd, cache_savings_usd, is_default = pricing.calculate_cost(
                    step.model,
                    step.uncached_input,
                    step.cache_read,
                    step.output_tokens,
                )
                compaction_flag = 1 if is_compaction(prev_prompt, step.total_prompt) else 0
                prev_prompt = step.total_prompt
                last_model = step.model

                existing_dur = self._conn.execute(
                    "SELECT duration_s FROM steps WHERE conversation_id = ? AND step_index = ?",
                    (conversation_id, step.step_index),
                ).fetchone()
                duration_s = existing_dur["duration_s"] if existing_dur is not None else None

                self._conn.execute(
                    "INSERT OR REPLACE INTO steps ("
                    "conversation_id, step_index, created_at, model, uncached_input, cache_read, "
                    "output_tokens, total_prompt, cost_usd, cache_savings_usd, cost_estimated, "
                    "tool_count, has_subagent, compaction, duration_s"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        conversation_id,
                        step.step_index,
                        step.created_at,
                        step.model,
                        step.uncached_input,
                        step.cache_read,
                        step.output_tokens,
                        step.total_prompt,
                        cost_usd,
                        cache_savings_usd,
                        1 if is_default else 0,
                        step.tool_count,
                        1 if step.has_subagent else 0,
                        compaction_flag,
                        duration_s,
                    ),
                )
                inserted += 1

            now = time.time()
            sess_first = first_ts if first_ts is not None else now
            sess_last = last_ts if last_ts is not None else now

            existing_sess = self._conn.execute(
                "SELECT workspace, first_seen, last_seen, last_model, user_turns "
                "FROM sessions WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if existing_sess is None:
                self._conn.execute(
                    "INSERT INTO sessions (conversation_id, workspace, first_seen, last_seen, last_model, "
                    "plan_tier, agent_state, transcript_path, user_turns) VALUES (?, ?, ?, ?, ?, '', '', ?, ?)",
                    (
                        conversation_id,
                        workspace or "",
                        sess_first,
                        sess_last,
                        last_model,
                        path_str,
                        user_turns_delta,
                    ),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET workspace = ?, first_seen = ?, last_seen = ?, last_model = ?, "
                    "transcript_path = ?, user_turns = ? WHERE conversation_id = ?",
                    (
                        workspace if workspace else existing_sess["workspace"],
                        min(float(existing_sess["first_seen"]), sess_first),
                        max(float(existing_sess["last_seen"]), sess_last),
                        last_model if last_model else existing_sess["last_model"],
                        path_str,
                        int(existing_sess["user_turns"]) + user_turns_delta,
                        conversation_id,
                    ),
                )

            self._conn.execute(
                "INSERT OR REPLACE INTO file_offsets (path, byte_offset, mtime, size) VALUES (?, ?, ?, ?)",
                (path_str, new_offset, st.st_mtime, st.st_size),
            )
            return inserted

    def sync_all_transcripts(
        self,
        brain_root: Path | None = None,
        pricing: PricingTable | None = None,
    ) -> int:
        root = brain_root if brain_root is not None else default_brain_dir()
        table = pricing if pricing is not None else PricingTable.load()
        total = 0
        for conv_id, transcript_path in discover_transcripts(root):
            total += self.sync_transcript(conv_id, transcript_path, table)
        return total

    def record_turn_start(
        self,
        conversation_id: str,
        started_at: float | None = None,
        invocation_num: int = 0,
        model: str = "",
    ) -> None:
        if not conversation_id:
            return
        ts = started_at if started_at is not None else time.time()
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO turn_starts (conversation_id, started_at, invocation_num, model) "
                "VALUES (?, ?, ?, ?)",
                (conversation_id, ts, int(invocation_num), model or ""),
            )

    def consume_turn_duration(
        self,
        conversation_id: str,
        finished_at: float | None = None,
    ) -> float | None:
        if not conversation_id:
            return None
        now = finished_at if finished_at is not None else time.time()
        with self._conn:
            row = self._conn.execute(
                "SELECT started_at FROM turn_starts WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM turn_starts WHERE conversation_id = ?", (conversation_id,))
            duration = now - float(row["started_at"])
            if duration <= 0.0 or duration >= 600.0:
                return None
            step_row = self._conn.execute(
                "SELECT step_index FROM steps WHERE conversation_id = ? AND duration_s IS NULL "
                "ORDER BY step_index DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if step_row is not None:
                self._conn.execute(
                    "UPDATE steps SET duration_s = ? WHERE conversation_id = ? AND step_index = ?",
                    (duration, conversation_id, int(step_row["step_index"])),
                )
            return duration

    def save_quota_snapshot(self, source: str, payload: dict[str, Any]) -> None:
        now = time.time()
        with self._conn:
            self._conn.execute(
                "INSERT INTO quota_snapshots (captured_at, source, payload_json) VALUES (?, ?, ?)",
                (now, source, json.dumps(payload, separators=(",", ":"))),
            )
            # Keep only the latest 100 quota snapshots to prevent unbounded growth.
            self._conn.execute(
                "DELETE FROM quota_snapshots WHERE id NOT IN ("
                "SELECT id FROM quota_snapshots ORDER BY id DESC LIMIT 100)"
            )

    def latest_quota_snapshot(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT captured_at, source, payload_json FROM quota_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except json.JSONDecodeError:
            return None
        return {
            "captured_at": float(row["captured_at"]),
            "source": str(row["source"]),
            "payload": payload,
        }

    def quick_session_totals(self, conversation_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT COUNT(*) AS steps, COALESCE(SUM(uncached_input), 0) AS uncached_input, "
            "COALESCE(SUM(cache_read), 0) AS cache_read, COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "COALESCE(SUM(cost_usd), 0.0) AS cost_usd, COALESCE(SUM(cache_savings_usd), 0.0) AS cache_savings_usd "
            "FROM steps WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return {
                "steps": 0,
                "uncached_input": 0,
                "cache_read": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "cache_savings_usd": 0.0,
            }
        return dict(row)
