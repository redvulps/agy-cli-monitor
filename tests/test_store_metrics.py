"""Unit tests for PricingTable, UsageStore (SQLite WAL), and metrics aggregation."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from agy_monitor.live import normalize_quotas, write_live_snapshot
from agy_monitor.metrics import compute_dashboard_snapshot
from agy_monitor.pricing import PricingTable
from agy_monitor.store import UsageStore


class TestStoreAndMetrics(unittest.TestCase):
    def test_pricing_override_and_cache_savings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ovr = Path(td) / "pricing.json"
            ovr.write_text(
                json.dumps({"my-custom-model": {"input": 4.0, "cache_read": 0.4, "output": 20.0}}),
                encoding="utf-8",
            )
            table = PricingTable.load(override_path=ovr)
            self.assertEqual(table.resolve("gemini-4-neon-xhigh").context_window, 1_000_000)
            self.assertEqual(table.resolve("claude-sonnet").context_window, 200_000)
            cost, saved, is_def = table.calculate_cost("my-custom-model-v2", 100_000, 900_000, 50_000)
            self.assertFalse(is_def)
            # 0.1*4 + 0.9*0.4 + 0.05*20 = 0.4 + 0.36 + 1.0 = 1.76
            self.assertAlmostEqual(cost, 1.76, places=6)
            # 0.9 * (4.0 - 0.4) = 3.24
            self.assertAlmostEqual(saved, 3.24, places=6)

            _, _, is_def_unknown = table.calculate_cost("totally-unknown-xyz", 1000, 0, 1000)
            self.assertTrue(is_def_unknown)

    def test_context_window_fallback_without_statusline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            db = td_path / "usage.db"
            empty_live = td_path / "live"
            transcript = td_path / "transcript.jsonl"
            now = time.time()
            transcript.write_text(
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": now - 5,
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 50_000,
                        "cache_read_tokens": 150_000,
                        "output_tokens": 1_000,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            pricing = PricingTable.load()
            with UsageStore(db) as store:
                store.sync_transcript("conv-nolive", transcript, pricing)
                snap = compute_dashboard_snapshot(store, live_dir=empty_live, now_ts=now, pricing=pricing)
                s = snap["active_session"]
                self.assertTrue(s["is_live"])
                self.assertTrue(s["context_estimated"])
                self.assertEqual(s["context_limit"], 1_000_000)
                self.assertAlmostEqual(s["context_pct"], 20.0, places=2)

    def test_real_agy_usage_json_groups_schema(self) -> None:
        payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.4933,
                                    "reset_time": "2026-12-14T04:30:33Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.7016,
                                    "reset_time": "2026-12-08T19:46:29Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 1,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                                {
                                    "id": "3p-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                            ],
                        },
                    ]
                },
            },
        }
        buckets = normalize_quotas(payload)
        self.assertEqual([b.name for b in buckets], ["Gemini 5h", "Gemini 7d", "Cl/GPT 5h", "Cl/GPT 7d"])
        self.assertAlmostEqual(buckets[0].remaining_pct, 70.16, places=2)
        self.assertAlmostEqual(buckets[1].remaining_pct, 49.33, places=2)
        self.assertEqual(buckets[2].remaining_pct, 100.0)
        self.assertIsNone(buckets[2].reset_in_seconds)
        self.assertIsNone(buckets[3].reset_in_seconds)

    def test_store_idempotent_sync_compaction_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            db = td_path / "usage.db"
            live_d = td_path / "live"
            transcript = td_path / "transcript.jsonl"

            now = time.time()
            entries = [
                {"step_index": 0, "type": "USER_INPUT", "created_at": now - 120},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": now - 110,
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 20_000,
                    "cache_read_tokens": 0,
                    "output_tokens": 1_000,
                },
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": now - 60,
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 5_000,
                    "cache_read_tokens": 55_000,
                    "output_tokens": 500,
                    "tool_calls": [{"name": "invoke_subagent"}],
                },
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "created_at": now - 10,
                    "model": "gemini-3-flash",
                    "input_tokens": 4_000,
                    "cache_read_tokens": 16_000,
                    "output_tokens": 400,
                },
            ]
            transcript.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

            pricing = PricingTable.load()
            with UsageStore(db) as store:
                n1 = store.sync_transcript("conv-abc", transcript, pricing, workspace="/repo/app")
                self.assertEqual(n1, 3)
                # Idempotent re-sync
                n2 = store.sync_transcript("conv-abc", transcript, pricing, workspace="/repo/app")
                self.assertEqual(n2, 0)

                # Record and attach turn duration
                store.record_turn_start("conv-abc", started_at=now - 14.0, invocation_num=3, model="gemini-3-flash")
                dur = store.consume_turn_duration("conv-abc", finished_at=now - 10.0)
                self.assertAlmostEqual(dur or 0.0, 4.0, places=3)

                write_live_snapshot(
                    {
                        "conversation_id": "conv-abc",
                        "model": "gemini-4-neon-xhigh",
                        "agent_state": "working",
                        "cwd": "/repo/app",
                        "context_window": {
                            "used_tokens": 20_000,
                            "context_window_size": 200_000,
                            "used_percentage": 10.0,
                        },
                        "quota": {
                            "5h_window": {
                                "remaining_fraction": 0.15,
                                "reset_in_seconds": 3600,
                            }
                        },
                    },
                    directory=live_d,
                )

                snap = compute_dashboard_snapshot(store, live_dir=live_d, now_ts=now)
                s = snap["active_session"]
                self.assertEqual(s["conversation_id"], "conv-abc")
                self.assertEqual(s["steps_count"], 3)
                self.assertEqual(s["user_turns"], 1)
                self.assertEqual(s["compactions"], 1)
                self.assertEqual(s["subagent_calls"], 1)
                self.assertEqual(s["uncached_input"], 29_000)
                self.assertEqual(s["cache_read"], 71_000)
                self.assertAlmostEqual(s["cache_hit_pct"], 71.0, places=3)
                self.assertAlmostEqual(s["avg_tps"] or 0.0, 100.0, places=2)
                self.assertGreater(s["cost_usd"], 0.0)
                self.assertGreater(s["cache_savings_usd"], 0.0)
                self.assertEqual(len(snap["models_session"]), 2)
                self.assertEqual(len(snap["quotas"]), 1)
                self.assertAlmostEqual(snap["quotas"][0]["remaining_pct"], 15.0, places=2)
                # Alerts should flag both compaction and low quota
                alert_codes = {item["code"] for item in snap["alert_items"]}
                self.assertIn("alert.compaction", alert_codes)
                self.assertIn("alert.low_quota", alert_codes)


if __name__ == "__main__":
    unittest.main()
