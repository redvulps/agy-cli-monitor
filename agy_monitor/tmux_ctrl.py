"""tmux sidebar pane controller with TMUX and TMUX_SOCKET+TMUX_PANE support."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .i18n import get_translator, normalize_locale
from .paths import repo_root
from .proc_watch import find_ancestor_agy_pid, find_descendant_agy_pid

MONITOR_OPTION = "@agy_monitor"


@dataclass(frozen=True)
class TmuxContext:
    base_cmd: list[str]
    target_pane: str | None


@dataclass(frozen=True)
class ToggleResult:
    ok: bool
    state: str
    pane_id: str | None
    message: str


def detect_tmux(
    env: Mapping[str, str] | None = None,
    probe_default_socket: bool = True,
) -> TmuxContext | None:
    environ = env if env is not None else os.environ
    tmux_bin = environ.get("TMUX_PROGRAM") or shutil.which("tmux")
    if not tmux_bin:
        return None

    target_pane = environ.get("TMUX_PANE") or None
    if environ.get("TMUX"):
        return TmuxContext(base_cmd=[tmux_bin], target_pane=target_pane)

    socket = environ.get("TMUX_SOCKET")
    if socket:
        return TmuxContext(base_cmd=[tmux_bin, "-S", socket], target_pane=target_pane)

    if environ.get("TERM_PROGRAM") == "tmux" or (
        probe_default_socket and environ.get("AGY_MONITOR_NO_SOCKET_PROBE") != "1"
    ):
        try:
            default_sock = Path(f"/tmp/tmux-{os.getuid()}/default")
            if default_sock.is_socket():
                return TmuxContext(base_cmd=[tmux_bin, "-S", str(default_sock)], target_pane=target_pane)
        except (AttributeError, OSError):
            pass

    return None


def _run_tmux(ctx: TmuxContext, args: list[str], timeout: float = 4.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ctx.base_cmd + args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def find_monitor_pane(ctx: TmuxContext) -> str | None:
    cmd = ["list-panes"]
    if ctx.target_pane:
        cmd += ["-t", ctx.target_pane]
    cmd += ["-F", f"#{{pane_id}}\t#{{{MONITOR_OPTION}}}"]

    try:
        proc = _run_tmux(ctx, cmd)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None

    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip() == "1":
            return parts[0].strip()
    return None


def _inspect_target_pane(ctx: TmuxContext) -> tuple[str | None, int | None, str]:
    cmd = ["display-message", "-p"]
    if ctx.target_pane:
        cmd += ["-t", ctx.target_pane]
    cmd += ["#{pane_id}\t#{pane_pid}\t#{pane_current_command}"]
    try:
        proc = _run_tmux(ctx, cmd)
    except (OSError, subprocess.SubprocessError):
        return ctx.target_pane, None, ""
    if proc.returncode != 0 or not proc.stdout.strip():
        return ctx.target_pane, None, ""
    parts = proc.stdout.strip().split("\t")
    pane_id = parts[0].strip() if len(parts) >= 1 and parts[0].strip() else ctx.target_pane
    pane_pid: int | None = None
    if len(parts) >= 2:
        try:
            pane_pid = int(parts[1].strip())
        except ValueError:
            pane_pid = None
    pane_cmd = parts[2].strip() if len(parts) >= 3 else ""
    return pane_id, pane_pid, pane_cmd


def _extract_socket(ctx: TmuxContext) -> str | None:
    if "-S" in ctx.base_cmd:
        idx = ctx.base_cmd.index("-S")
        if idx + 1 < len(ctx.base_cmd):
            return ctx.base_cmd[idx + 1]
    return None


def build_monitor_command(
    conversation_id: str | None = None,
    tab: int | None = None,
    interval: float = 1.0,
    lang: str | None = None,
    pin: bool = False,
    watch_pid: int | None = None,
    watch_pane: str | None = None,
    watch_socket: str | None = None,
) -> str:
    script = repo_root() / "bin" / "agy-monitor"
    argv = [sys.executable or "python3", str(script), "--interval", str(interval)]
    if pin and conversation_id:
        argv += ["--conversation", conversation_id, "--pin"]
    if tab is not None:
        argv += ["--tab", str(tab)]
    norm_lang = normalize_locale(lang)
    if norm_lang:
        argv += ["--lang", norm_lang]
    if watch_pid is not None and watch_pid > 0:
        argv += ["--watch-pid", str(watch_pid)]
    if watch_pane:
        argv += ["--watch-pane", watch_pane]
    if watch_socket:
        argv += ["--watch-socket", watch_socket]
    return " ".join(shlex.quote(arg) for arg in argv)


def toggle_sidebar(
    action: str = "toggle",
    width: int = 44,
    side: str = "right",
    conversation_id: str | None = None,
    tab: int | None = None,
    lang: str | None = None,
    pin: bool = False,
    env: Mapping[str, str] | None = None,
) -> ToggleResult:
    tr = get_translator(lang=lang, env=env)
    act = (action or "toggle").strip().lower()
    if act in ("on",):
        act = "open"
    elif act in ("off",):
        act = "close"

    ctx = detect_tmux(env=env)
    if ctx is None:
        script = repo_root() / "bin" / "agy-monitor"
        return ToggleResult(
            ok=False,
            state="unavailable",
            pane_id=None,
            message=tr.t("tmux.no_tmux", script=script),
        )

    if act == "popup":
        clamped_width = max(36, min(120, int(width)))
        src_pane, src_pid, _ = _inspect_target_pane(ctx)
        watch_pid = find_descendant_agy_pid(src_pid) if src_pid else None
        if watch_pid is None:
            watch_pid = find_ancestor_agy_pid()
        watch_socket = _extract_socket(ctx)
        monitor_cmd = build_monitor_command(
            conversation_id=conversation_id,
            tab=tab,
            lang=lang,
            pin=pin,
            watch_pid=watch_pid,
            watch_pane=src_pane,
            watch_socket=watch_socket,
        )
        popup_args = ["display-popup", "-E", "-w", str(clamped_width), "-h", "85%", "-x", "R", "-y", "C"]
        if ctx.target_pane:
            popup_args += ["-t", ctx.target_pane]
        popup_args.append(monitor_cmd)
        try:
            subprocess.Popen(
                ctx.base_cmd + popup_args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ToggleResult(False, "error", None, tr.t("tmux.split_failed", err=exc))
        return ToggleResult(True, "popup", None, tr.t("tmux.popup_opened"))

    existing = find_monitor_pane(ctx)

    if act == "status":
        if existing:
            return ToggleResult(True, "open", existing, tr.t("tmux.status_open", pane=existing))
        return ToggleResult(True, "closed", None, tr.t("tmux.status_closed"))

    # Remote tab switch when sidebar is already open and a specific tab was requested
    if existing and tab is not None and act in ("toggle", "open"):
        try:
            _run_tmux(ctx, ["send-keys", "-t", existing, str(tab)])
        except (OSError, subprocess.SubprocessError) as exc:
            return ToggleResult(False, "error", existing, tr.t("tmux.split_failed", err=exc))
        return ToggleResult(True, "open", existing, tr.t("tmux.switched_tab", tab=tab, pane=existing))

    if act == "close" or (act == "toggle" and existing):
        if not existing:
            return ToggleResult(True, "closed", None, tr.t("tmux.already_closed"))
        try:
            proc = _run_tmux(ctx, ["kill-pane", "-t", existing])
        except (OSError, subprocess.SubprocessError) as exc:
            return ToggleResult(False, "error", existing, tr.t("tmux.kill_failed", pane=existing, err=exc))
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            return ToggleResult(False, "error", existing, tr.t("tmux.kill_err", err=err))
        return ToggleResult(True, "closed", existing, tr.t("tmux.closed", pane=existing))

    # Open path
    if existing:
        return ToggleResult(True, "open", existing, tr.t("tmux.already_open", pane=existing))

    clamped_width = max(32, min(120, int(width)))
    src_pane, src_pid, _ = _inspect_target_pane(ctx)
    watch_pid = find_descendant_agy_pid(src_pid) if src_pid else None
    if watch_pid is None:
        watch_pid = find_ancestor_agy_pid()
    watch_socket = _extract_socket(ctx)
    monitor_cmd = build_monitor_command(
        conversation_id=conversation_id,
        tab=tab,
        lang=lang,
        pin=pin,
        watch_pid=watch_pid,
        watch_pane=src_pane,
        watch_socket=watch_socket,
    )

    split_args = ["split-window", "-h", "-d"]
    if side == "left":
        split_args.append("-b")
    split_args += ["-l", str(clamped_width)]
    if ctx.target_pane:
        split_args += ["-t", ctx.target_pane]
    split_args += ["-P", "-F", "#{pane_id}", monitor_cmd]

    try:
        proc = _run_tmux(ctx, split_args)
    except (OSError, subprocess.SubprocessError) as exc:
        return ToggleResult(False, "error", None, tr.t("tmux.split_failed", err=exc))

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        return ToggleResult(False, "error", None, tr.t("tmux.split_err", err=err))

    pane_id = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else None
    if pane_id:
        try:
            _run_tmux(ctx, ["set-option", "-p", "-t", pane_id, MONITOR_OPTION, "1"])
            _run_tmux(ctx, ["select-pane", "-t", pane_id, "-T", "agy-monitor"])
        except (OSError, subprocess.SubprocessError):
            pass

    side_lbl = tr.t("side.left") if side == "left" else tr.t("side.right")
    return ToggleResult(
        True,
        "open",
        pane_id,
        tr.t("tmux.opened", side=side_lbl, width=clamped_width, pane=pane_id or "?"),
    )


def parse_monitor_args(raw_args: str) -> tuple[str, int, str, int | None, str | None]:
    """Parse freeform `/monitor ...` arguments into (action, width, side, tab, lang)."""
    action = "toggle"
    width = 44
    side = "right"
    tab: int | None = None
    lang: str | None = None

    tokens = shlex.split(raw_args) if raw_args.strip() else []
    i = 0
    while i < len(tokens):
        tok = tokens[i].lower()
        if tok in ("toggle", "open", "on", "close", "off", "status", "popup"):
            action = tok
        elif tok in ("left", "right"):
            side = tok
        elif tok in ("width", "--width", "-w") and i + 1 < len(tokens):
            try:
                width = int(tokens[i + 1])
            except ValueError:
                pass
            i += 1
        elif tok in ("tab", "--tab", "-t") and i + 1 < len(tokens):
            try:
                t = int(tokens[i + 1])
                if 1 <= t <= 4:
                    tab = t
            except ValueError:
                pass
            i += 1
        elif tok in ("lang", "--lang", "-l") and i + 1 < len(tokens):
            lang = normalize_locale(tokens[i + 1]) or tokens[i + 1]
            i += 1
        i += 1
    return action, width, side, tab, lang


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Toggle persistent tmux sidebar for agy-cli-monitor")
    parser.add_argument(
        "action",
        nargs="?",
        default="toggle",
        choices=("toggle", "open", "on", "close", "off", "status", "popup"),
    )
    parser.add_argument("--width", "-w", type=int, default=44)
    parser.add_argument("--left", action="store_true")
    parser.add_argument("--right", action="store_true")
    parser.add_argument("--conversation", default=None)
    parser.add_argument("--pin", action="store_true", help="Pin sidebar to the given conversation ID")
    parser.add_argument("--tab", type=int, choices=(1, 2, 3, 4), default=None)
    parser.add_argument("--lang", "-l", default=None)
    args = parser.parse_args(argv)

    side = "left" if args.left else "right"
    conv_id = args.conversation or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or None
    result = toggle_sidebar(
        action=args.action,
        width=args.width,
        side=side,
        conversation_id=conv_id,
        tab=args.tab,
        lang=args.lang,
        pin=args.pin,
    )
    sys.stdout.write(result.message + "\n")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
