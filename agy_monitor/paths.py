"""Filesystem path resolution for agy-cli-monitor."""

from __future__ import annotations

import os
import re
from pathlib import Path

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_pricing_path() -> Path:
    return repo_root() / "config" / "default_pricing.json"


def pricing_override_path() -> Path:
    env = os.environ.get("AGY_MONITOR_PRICING")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "agy-monitor" / "pricing.json"


def data_dir(create: bool = True) -> Path:
    env = os.environ.get("AGY_MONITOR_DATA_DIR")
    base = Path(env).expanduser() if env else (Path.home() / ".local" / "share" / "agy-monitor")
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def db_path(create_parent: bool = True) -> Path:
    return data_dir(create=create_parent) / "usage.db"


def live_dir(create: bool = True) -> Path:
    path = data_dir(create=create) / "live"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def sanitize_id(value: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", value.strip())
    cleaned = cleaned.strip("._")
    return cleaned or "unknown"


def live_latest_path(create_parent: bool = True) -> Path:
    return live_dir(create=create_parent) / "latest.json"


def live_session_path(conversation_id: str, create_parent: bool = True) -> Path:
    return live_dir(create=create_parent) / f"{sanitize_id(conversation_id)}.json"


def brain_dir() -> Path:
    env = os.environ.get("AGY_BRAIN_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli" / "brain"


def discover_transcripts(root: Path | None = None) -> list[tuple[str, Path]]:
    base = root if root is not None else brain_dir()
    if not base.exists() or not base.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    try:
        entries = list(base.iterdir())
    except OSError:
        return []
    for child in entries:
        if not child.is_dir():
            continue
        transcript = child / ".system_generated" / "logs" / "transcript.jsonl"
        if transcript.is_file():
            found.append((child.name, transcript))
    found.sort(key=lambda item: item[0])
    return found
