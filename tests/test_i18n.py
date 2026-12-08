"""Unit tests for i18n (en, pt-BR, es, ja, zh) and CJK double-width rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agy_monitor.ansi import pad_ansi, truncate_ansi, vis_len
from agy_monitor.i18n import (
    SUPPORTED_LOCALES,
    detect_locale,
    load_catalog,
    next_locale,
    normalize_locale,
    save_locale_pref,
)
from agy_monitor.tui import TuiState, _handle_key, render_frame
from tests.test_tui_render import _sample_snapshot


class TestI18nAndCjk(unittest.TestCase):
    def test_all_locale_catalogs_have_exact_key_parity(self) -> None:
        base_keys = set(load_catalog("en").keys())
        self.assertGreater(len(base_keys), 40)
        for loc in SUPPORTED_LOCALES:
            cat = load_catalog(loc)
            self.assertEqual(set(cat.keys()), base_keys, f"Key mismatch in {loc}.json")
            for k, v in cat.items():
                self.assertTrue(v.strip(), f"Empty translation for {loc}:{k}")

    def test_normalize_and_detect_locale_priority(self) -> None:
        self.assertEqual(normalize_locale("ptbr"), "pt-BR")
        self.assertEqual(normalize_locale("pt_BR.UTF-8"), "pt-BR")
        self.assertEqual(normalize_locale("es_MX.UTF-8"), "es")
        self.assertEqual(normalize_locale("jp"), "ja")
        self.assertEqual(normalize_locale("ja_JP.UTF-8"), "ja")
        self.assertEqual(normalize_locale("zh_CN.UTF-8"), "zh")
        self.assertEqual(normalize_locale("cn"), "zh")
        self.assertIsNone(normalize_locale("C.UTF-8"))
        self.assertIsNone(normalize_locale("POSIX"))

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Default fallback
            self.assertEqual(detect_locale(env={}, data_directory=td_path), "en")
            # LANG fallback
            self.assertEqual(detect_locale(env={"LANG": "ja_JP.UTF-8"}, data_directory=td_path), "ja")
            # Saved pref overrides LANG
            save_locale_pref("zh", data_directory=td_path)
            self.assertEqual(detect_locale(env={"LANG": "ja_JP.UTF-8"}, data_directory=td_path), "zh")
            # AGY_MONITOR_LANG overrides saved pref
            self.assertEqual(
                detect_locale(env={"LANG": "ja_JP.UTF-8", "AGY_MONITOR_LANG": "es"}, data_directory=td_path),
                "es",
            )
            # Explicit overrides everything
            self.assertEqual(
                detect_locale(
                    explicit="ptbr",
                    env={"LANG": "ja_JP.UTF-8", "AGY_MONITOR_LANG": "es"},
                    data_directory=td_path,
                ),
                "pt-BR",
            )

    def test_cjk_double_width_measurement_and_truncation(self) -> None:
        self.assertEqual(vis_len("会话"), 4)
        self.assertEqual(vis_len("セッション"), 10)
        # Truncating 2-cell chars at odd width 5 must not overflow to 6 cells
        clipped = truncate_ansi("セッション", 5)
        self.assertLessEqual(vis_len(clipped), 5)
        self.assertEqual(vis_len(clipped), 4)
        padded = pad_ansi("セッション", 5)
        self.assertEqual(vis_len(padded), 5)

    def test_render_frame_all_5_locales_all_tabs_no_overflow(self) -> None:
        snap = _sample_snapshot()
        snap["alert_items"] = [
            {"code": "alert.compaction", "params": {"n": 1}},
            {"code": "alert.low_quota", "params": {"name": "5h_window", "pct": "15"}},
        ]
        for loc in SUPPORTED_LOCALES:
            for tab in (1, 2, 3, 4):
                for width, height in ((36, 20), (44, 30), (80, 32)):
                    lines = render_frame(snap, width, height, TuiState(tab=tab, color=True, lang=loc))
                    self.assertEqual(len(lines), height, f"loc={loc} tab={tab} {width}x{height}")
                    for idx, line in enumerate(lines):
                        self.assertLessEqual(
                            vis_len(line),
                            width,
                            f"overflow loc={loc} tab={tab} line={idx} vis={vis_len(line)} > {width}",
                        )

    def test_l_hotkey_cycles_all_5_locales(self) -> None:
        snap = _sample_snapshot()
        st = TuiState(lang="en")
        seen = [st.lang]
        for _ in range(len(SUPPORTED_LOCALES)):
            _handle_key("l", st, snap, persist_lang=False)
            seen.append(st.lang)
        self.assertEqual(seen, ["en", "pt-BR", "es", "ja", "zh", "en"])
        self.assertEqual(next_locale("zh"), "en")


if __name__ == "__main__":
    unittest.main()
