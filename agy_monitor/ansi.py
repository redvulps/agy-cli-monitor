"""Pure-stdlib 24-bit ANSI styling, width clipping, bars, and sparklines."""

from __future__ import annotations

import re
import unicodedata

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SPARK_CHARS = "▁▂▃▄▅▆▇█"

# Palette tuned for dark terminals
C_CYAN = (86, 212, 221)
C_BLUE = (110, 168, 254)
C_TEAL = (78, 205, 196)
C_GREEN = (98, 214, 134)
C_AMBER = (246, 193, 119)
C_RED = (242, 112, 126)
C_PURPLE = (188, 148, 255)
C_WHITE = (236, 240, 244)
C_MUTED = (130, 142, 158)
C_DIM = (84, 94, 108)
C_BG_HEADER = (26, 33, 46)
C_BG_TAB_BAR = (30, 38, 52)
C_TAB_INACTIVE_FG = (170, 182, 198)
C_BG_TAB_ACTIVE = (56, 86, 126)
C_BG_ALERT = (72, 30, 38)


def char_width(ch: str) -> int:
    if not ch or ord(ch) < 32 or unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def vis_len(text: str) -> int:
    return sum(char_width(ch) for ch in strip_ansi(text))


def fg(rgb: tuple[int, int, int], text: str, color: bool = True) -> str:
    if not color or not text:
        return text
    r, g, b = rgb
    return f"\x1b[38;2;{r};{g};{b}m{text}\x1b[0m"


def style(
    text: str,
    fg_rgb: tuple[int, int, int] | None = None,
    bg_rgb: tuple[int, int, int] | None = None,
    bold: bool = False,
    dim: bool = False,
    color: bool = True,
) -> str:
    if not color or not text:
        return text
    codes: list[str] = []
    if bold:
        codes.append("1")
    if dim:
        codes.append("2")
    if fg_rgb is not None:
        r, g, b = fg_rgb
        codes.append(f"38;2;{r};{g};{b}")
    if bg_rgb is not None:
        r, g, b = bg_rgb
        codes.append(f"48;2;{r};{g};{b}")
    if not codes:
        return text
    return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"


def truncate_ansi(text: str, max_width: int) -> str:
    """Truncate text containing ANSI CSI sequences strictly to max_width visible cells."""
    if max_width <= 0:
        return ""
    if vis_len(text) <= max_width:
        return text

    out: list[str] = []
    visible = 0
    idx = 0
    n = len(text)
    has_ansi = False

    while idx < n and visible < max_width:
        if text[idx] == "\x1b":
            m = _ANSI_RE.match(text, idx)
            if m:
                out.append(m.group(0))
                idx = m.end()
                has_ansi = True
                continue
        ch = text[idx]
        cw = char_width(ch)
        if visible + cw > max_width:
            break
        out.append(ch)
        visible += cw
        idx += 1

    if has_ansi:
        out.append("\x1b[0m")
    return "".join(out)


def pad_ansi(text: str, width: int, align: str = "left") -> str:
    clipped = truncate_ansi(text, width)
    gap = width - vis_len(clipped)
    if gap <= 0:
        return clipped
    if align == "right":
        return (" " * gap) + clipped
    if align == "center":
        left = gap // 2
        right = gap - left
        return (" " * left) + clipped + (" " * right)
    return clipped + (" " * gap)


def threshold_color(used_pct: float) -> tuple[int, int, int]:
    if used_pct >= 90.0:
        return C_RED
    if used_pct >= 70.0:
        return C_AMBER
    return C_GREEN


def hbar(
    fraction: float,
    width: int,
    fill_rgb: tuple[int, int, int] = C_TEAL,
    empty_rgb: tuple[int, int, int] = C_DIM,
    color: bool = True,
) -> str:
    width = max(1, int(width))
    clamped = max(0.0, min(1.0, float(fraction)))
    filled = int(round(clamped * width))
    empty = width - filled
    left = fg(fill_rgb, "█" * filled, color=color) if filled else ""
    right = fg(empty_rgb, "░" * empty, color=color) if empty else ""
    return left + right


def sparkline(
    values: list[float],
    width: int,
    rgb: tuple[int, int, int] = C_CYAN,
    color: bool = True,
) -> str:
    width = max(1, int(width))
    if not values:
        return fg(C_DIM, "·" * min(width, 12), color=color)

    series = values[-width:]
    hi = max(series)
    lo = min(series)
    span = hi - lo
    chars: list[str] = []
    for v in series:
        if hi <= 0.0:
            idx = 0
        elif span <= 1e-12:
            idx = 3
        else:
            norm = (v - lo) / span
            idx = int(round(norm * (len(_SPARK_CHARS) - 1)))
            idx = max(0, min(len(_SPARK_CHARS) - 1, idx))
        chars.append(_SPARK_CHARS[idx])
    return fg(rgb, "".join(chars), color=color)


def sparkline_multiline(
    values: list[float],
    width: int,
    height: int = 4,
    color: bool = True,
) -> list[str]:
    """Render a vertical block bar chart of `height` rows (height * 8 sub-levels)."""
    w = max(1, int(width))
    h = max(1, int(height))
    series = [max(0.0, float(v)) for v in values[-w:]]
    pad_left = w - len(series)

    hi = max(series) if series else 0.0
    max_levels = h * 8
    levels: list[int] = []
    for v in series:
        if hi <= 0.0 or v <= 0.0:
            levels.append(0)
        else:
            lvl = int(round((v / hi) * max_levels))
            levels.append(max(1, min(max_levels, lvl)))

    row_colors = (C_TEAL, C_BLUE, C_PURPLE, C_RED)
    rows: list[str] = []
    for r in range(h - 1, -1, -1):
        base = r * 8
        rgb = row_colors[min(r, len(row_colors) - 1)]
        if pad_left > 0:
            left_pad = fg(C_DIM, "·" * pad_left, color=color) if r == 0 else (" " * pad_left)
        else:
            left_pad = ""

        chars: list[str] = []
        for lvl in levels:
            rem = lvl - base
            if rem <= 0:
                chars.append("·" if r == 0 else " ")
            elif rem >= 8:
                chars.append(_SPARK_CHARS[7])
            else:
                chars.append(_SPARK_CHARS[rem - 1])

        body = "".join(chars)
        if color and any(c not in (" ", "·") for c in chars):
            # Color active bars in this band while keeping empty/baseline subtle.
            colored_parts: list[str] = []
            for c in chars:
                if c == " ":
                    colored_parts.append(" ")
                elif c == "·":
                    colored_parts.append(fg(C_DIM, "·", color=True))
                else:
                    colored_parts.append(fg(rgb, c, color=True))
            rows.append(left_pad + "".join(colored_parts))
        elif color and r == 0 and body:
            rows.append(left_pad + fg(C_DIM, body, color=True))
        else:
            rows.append(left_pad + body)

    return rows


def fmt_tokens(count: float | int) -> str:
    n = float(count)
    if abs(n) >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs(n) >= 10_000:
        return f"{n / 1_000:.1f}k"
    if abs(n) >= 1_000:
        return f"{n / 1_000:.2f}k"
    return f"{int(round(n))}"


def fmt_usd(amount: float) -> str:
    a = float(amount)
    if a <= 0.0:
        return "$0.00"
    if a < 0.01:
        return f"${a:.4f}"
    if a < 10.0:
        return f"${a:.3f}"
    return f"${a:.2f}"


def fmt_pct(pct: float) -> str:
    p = max(0.0, min(100.0, float(pct)))
    if p >= 99.95:
        return "100%"
    if p >= 10.0:
        return f"{p:.0f}%"
    return f"{p:.1f}%"


def fmt_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "--"
    s = int(max(0, round(float(seconds))))
    if s < 60:
        return f"{s}s"
    m, rem_s = divmod(s, 60)
    if m < 60:
        return f"{m}m{rem_s:02d}s" if m < 10 else f"{m}m"
    h, rem_m = divmod(m, 60)
    if h < 24:
        return f"{h}h{rem_m:02d}m"
    d, rem_h = divmod(h, 24)
    return f"{d}d{rem_h}h"


def short_model(model: str | None, max_len: int = 18) -> str:
    name = (model or "unknown").strip()
    if not name:
        return "unknown"
    replacements = (
        ("gemini-", "gem-"),
        ("claude-", "cld-"),
        ("-preview", ""),
        ("-latest", ""),
    )
    for src, dst in replacements:
        name = name.replace(src, dst)
    if vis_len(name) > max_len:
        if max_len <= 1:
            return truncate_ansi(name, max_len)
        return truncate_ansi(name, max_len - 1) + "…"
    return name
