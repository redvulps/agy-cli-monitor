"""Unit tests for incremental transcript.jsonl parsing and compaction heuristics."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agy_monitor.store import is_compaction
from agy_monitor.transcript import read_transcript_incremental


class TestTranscriptParser(unittest.TestCase):
    def test_real_schema_uncached_plus_cache_read(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.jsonl"
            lines = [
                json.dumps(
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "created_at": "2026-12-08T14:46:28Z",
                        "content": "hello",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-08T14:46:28Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 16874,
                        "cache_read_tokens": 0,
                        "output_tokens": 767,
                        "tool_calls": [{"name": "read_file"}],
                    }
                ),
                json.dumps(
                    {
                        "step_index": 6,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-08T14:46:54Z",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 5544,
                        "cache_read_tokens": 16875,
                        "output_tokens": 502,
                        "tool_calls": [{"name": "invoke_subagent"}],
                    }
                ),
            ]
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

            steps, offset, truncated = read_transcript_incremental(p, 0)
            self.assertFalse(truncated)
            self.assertEqual(offset, p.stat().st_size)
            self.assertEqual(len(steps), 3)

            self.assertTrue(steps[0].is_user_input)
            self.assertEqual(steps[1].uncached_input, 16874)
            self.assertEqual(steps[1].cache_read, 0)
            self.assertEqual(steps[1].total_prompt, 16874)
            self.assertFalse(steps[1].has_subagent)

            # input_tokens is uncached; total_prompt = input_tokens + cache_read_tokens
            self.assertEqual(steps[2].uncached_input, 5544)
            self.assertEqual(steps[2].cache_read, 16875)
            self.assertEqual(steps[2].total_prompt, 22419)
            self.assertTrue(steps[2].has_subagent)

    def test_partial_line_and_incremental_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.jsonl"
            line1 = json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T14:46:28Z",
                    "model": "gemini-4-neon",
                    "input_tokens": 1000,
                    "cache_read_tokens": 0,
                    "output_tokens": 100,
                }
            )
            partial = '{"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 500'
            p.write_text(line1 + "\n" + partial, encoding="utf-8")

            steps1, off1, _ = read_transcript_incremental(p, 0)
            self.assertEqual(len(steps1), 1)
            self.assertEqual(off1, len((line1 + "\n").encode("utf-8")))

            # Complete the second line
            with p.open("a", encoding="utf-8") as fh:
                fh.write(', "cache_read_tokens": 1000, "output_tokens": 50, "model": "gemini-4-neon"}\n')

            steps2, off2, _ = read_transcript_incremental(p, off1)
            self.assertEqual(len(steps2), 1)
            self.assertEqual(steps2[0].step_index, 2)
            self.assertEqual(steps2[0].total_prompt, 1500)
            self.assertEqual(off2, p.stat().st_size)

    def test_truncation_resets_offset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.jsonl"
            line = json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "model": "flash",
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 20,
                }
            )
            p.write_text(line + "\n", encoding="utf-8")
            steps, off, truncated = read_transcript_incremental(p, byte_offset=999999)
            self.assertTrue(truncated)
            self.assertEqual(len(steps), 1)
            self.assertEqual(off, p.stat().st_size)

    def test_compaction_heuristic(self) -> None:
        self.assertTrue(is_compaction(80_000, 35_000))
        self.assertFalse(is_compaction(80_000, 75_000))
        self.assertFalse(is_compaction(10_000, 2_000))
        self.assertFalse(is_compaction(None, 50_000))


if __name__ == "__main__":
    unittest.main()
