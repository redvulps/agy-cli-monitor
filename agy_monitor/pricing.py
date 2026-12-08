"""Configurable USD per-1M-token pricing table."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import default_pricing_path, pricing_override_path


@dataclass(frozen=True)
class ModelPrice:
    input_per_m: float
    cache_read_per_m: float
    output_per_m: float
    matched_key: str
    is_default: bool = False
    context_window: int = 200_000


class PricingTable:
    """Resolves model slugs to API-equivalent USD pricing and context window limits."""

    def __init__(self, entries: dict[str, dict[str, Any]], default: dict[str, Any]) -> None:
        default_ctx = int(default.get("context_window", 200_000))
        self._default: dict[str, Any] = {
            "input": float(default.get("input", 2.50)),
            "cache_read": float(default.get("cache_read", 0.25)),
            "output": float(default.get("output", 10.00)),
            "context_window": default_ctx,
        }
        self._entries: dict[str, dict[str, Any]] = {
            k.lower(): {
                "input": float(v.get("input", self._default["input"])),
                "cache_read": float(v.get("cache_read", self._default["cache_read"])),
                "output": float(v.get("output", self._default["output"])),
                "context_window": int(v.get("context_window", default_ctx)),
            }
            for k, v in entries.items()
            if isinstance(v, dict)
        }
        self._sorted_keys: list[str] = sorted(self._entries.keys(), key=len, reverse=True)

    @classmethod
    def load(
        cls,
        default_path: Path | None = None,
        override_path: Path | None = None,
    ) -> "PricingTable":
        def_path = default_path if default_path is not None else default_pricing_path()
        ovr_path = override_path if override_path is not None else pricing_override_path()

        raw: dict[str, Any] = {}
        if def_path.is_file():
            try:
                raw = json.loads(def_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}

        if ovr_path.is_file():
            try:
                override = json.loads(ovr_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    raw.update(override)
            except (OSError, json.JSONDecodeError):
                pass

        default_entry = raw.get("_default")
        if not isinstance(default_entry, dict):
            default_entry = {"input": 2.50, "cache_read": 0.25, "output": 10.00}

        entries = {
            k: v
            for k, v in raw.items()
            if not k.startswith("_") and isinstance(v, dict)
        }
        return cls(entries=entries, default=default_entry)

    def resolve(self, model_name: str | None) -> ModelPrice:
        slug = (model_name or "").strip().lower()
        if slug and slug in self._entries:
            e = self._entries[slug]
            return ModelPrice(
                input_per_m=e["input"],
                cache_read_per_m=e["cache_read"],
                output_per_m=e["output"],
                matched_key=slug,
                is_default=False,
                context_window=e["context_window"],
            )

        if slug:
            for key in self._sorted_keys:
                if slug.startswith(key) or key in slug:
                    e = self._entries[key]
                    return ModelPrice(
                        input_per_m=e["input"],
                        cache_read_per_m=e["cache_read"],
                        output_per_m=e["output"],
                        matched_key=key,
                        is_default=False,
                        context_window=e["context_window"],
                    )

        return ModelPrice(
            input_per_m=self._default["input"],
            cache_read_per_m=self._default["cache_read"],
            output_per_m=self._default["output"],
            matched_key="_default",
            is_default=True,
            context_window=self._default["context_window"],
        )

    def calculate_cost(
        self,
        model_name: str | None,
        uncached_input: int,
        cache_read: int,
        output_tokens: int,
    ) -> tuple[float, float, bool]:
        """Return (cost_usd, cache_savings_usd, is_default_price)."""
        price = self.resolve(model_name)
        u_in = max(0, int(uncached_input))
        c_read = max(0, int(cache_read))
        out = max(0, int(output_tokens))

        cost_usd = (
            u_in * price.input_per_m
            + c_read * price.cache_read_per_m
            + out * price.output_per_m
        ) / 1_000_000.0
        cache_savings_usd = max(
            0.0,
            c_read * (price.input_per_m - price.cache_read_per_m) / 1_000_000.0,
        )
        return cost_usd, cache_savings_usd, price.is_default
