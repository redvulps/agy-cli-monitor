"""Zero-dependency i18n loader supporting en, pt-BR, es, ja, and zh."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from .paths import data_dir

SUPPORTED_LOCALES: tuple[str, ...] = ("en", "pt-BR", "es", "ja", "zh")

_SHORT_CODES: dict[str, str] = {
    "en": "en",
    "pt-BR": "pt",
    "es": "es",
    "ja": "ja",
    "zh": "zh",
}

_LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def normalize_locale(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().split(".", 1)[0].split("@", 1)[0].strip().lower()
    if not cleaned or cleaned in ("c", "posix"):
        return None
    cleaned = cleaned.replace("_", "-")

    if cleaned == "en" or cleaned.startswith("en-"):
        return "en"
    if cleaned in ("pt", "ptbr", "pt-br") or cleaned.startswith("pt-"):
        return "pt-BR"
    if cleaned == "es" or cleaned.startswith("es-"):
        return "es"
    if cleaned in ("ja", "jp") or cleaned.startswith("ja-") or cleaned.startswith("jp-"):
        return "ja"
    if cleaned in ("zh", "cn") or cleaned.startswith("zh-") or cleaned.startswith("cn-"):
        return "zh"
    return None


def _prefs_path(data_directory: Path | None = None, create: bool = False) -> Path:
    base = data_directory if data_directory is not None else data_dir(create=create)
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base / "prefs.json"


def load_saved_locale(data_directory: Path | None = None) -> str | None:
    path = _prefs_path(data_directory=data_directory, create=False)
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return normalize_locale(str(obj.get("lang") or ""))
    except (OSError, json.JSONDecodeError):
        return None
    return None


def save_locale_pref(locale: str, data_directory: Path | None = None) -> None:
    norm = normalize_locale(locale) or "en"
    path = _prefs_path(data_directory=data_directory, create=True)
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing["lang"] = norm
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def detect_locale(
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
    data_directory: Path | None = None,
) -> str:
    environ = env if env is not None else os.environ

    norm = normalize_locale(explicit)
    if norm:
        return norm

    norm = normalize_locale(environ.get("AGY_MONITOR_LANG"))
    if norm:
        return norm

    saved = load_saved_locale(data_directory=data_directory)
    if saved:
        return saved

    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        norm = normalize_locale(environ.get(key))
        if norm:
            return norm

    return "en"


@lru_cache(maxsize=8)
def load_catalog(locale: str) -> dict[str, str]:
    path = _LOCALES_DIR / f"{locale}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


class Translator:
    def __init__(self, locale: str) -> None:
        self.locale = normalize_locale(locale) or "en"
        self._fallback = load_catalog("en")
        self._catalog = load_catalog(self.locale) if self.locale != "en" else self._fallback

    @property
    def short_code(self) -> str:
        return _SHORT_CODES.get(self.locale, "en")

    def t(self, key: str, **kwargs: Any) -> str:
        template = self._catalog.get(key) or self._fallback.get(key) or key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return template


def get_translator(
    lang: str | None = None,
    env: Mapping[str, str] | None = None,
    data_directory: Path | None = None,
) -> Translator:
    resolved = detect_locale(explicit=lang, env=env, data_directory=data_directory)
    return Translator(resolved)


def next_locale(current: str) -> str:
    norm = normalize_locale(current) or "en"
    idx = SUPPORTED_LOCALES.index(norm) if norm in SUPPORTED_LOCALES else 0
    return SUPPORTED_LOCALES[(idx + 1) % len(SUPPORTED_LOCALES)]
