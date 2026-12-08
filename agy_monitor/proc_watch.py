"""Process and tmux pane lifecycle watcher so the sidebar exits when agy exits."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections import deque
from pathlib import Path


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False

    proc_stat = Path(f"/proc/{pid}/stat")
    if Path("/proc").is_dir():
        if not proc_stat.exists():
            return False
        try:
            raw = proc_stat.read_text(encoding="utf-8", errors="ignore")
            rparen = raw.rfind(")")
            if rparen >= 0:
                rest = raw[rparen + 2 :].split()
                if rest and rest[0] in ("Z", "X", "x"):
                    return False
        except OSError:
            return False
        return True

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_proc_table() -> dict[int, tuple[int, str]]:
    """Scan /proc/[0-9]+/stat -> {pid: (ppid, comm)}."""
    table: dict[int, tuple[int, str]] = {}
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return table
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return table
    for entry in entries:
        name = entry.name
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            raw = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lparen = raw.find("(")
        rparen = raw.rfind(")")
        if lparen < 0 or rparen <= lparen:
            continue
        comm = raw[lparen + 1 : rparen]
        rest = raw[rparen + 2 :].split()
        if len(rest) < 2:
            continue
        try:
            ppid = int(rest[1])
        except ValueError:
            continue
        table[pid] = (ppid, comm)
    return table


def _proc_is_agy(pid: int, comm: str, use_real_proc: bool) -> bool:
    if comm == "agy":
        return True
    if not use_real_proc:
        return False
    try:
        raw_cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
        if raw_cmd:
            argv0 = raw_cmd.split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
            if os.path.basename(argv0) == "agy":
                return True
    except OSError:
        pass
    return False


def find_descendant_agy_pid(
    root_pid: int,
    proc_table: dict[int, tuple[int, str]] | None = None,
) -> int | None:
    if root_pid <= 0:
        return None
    use_real = proc_table is None
    table = _read_proc_table() if use_real else proc_table
    if not table or root_pid not in table:
        return None

    children: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)

    self_pid = os.getpid()
    seen: set[int] = set()
    queue: deque[int] = deque([root_pid])
    while queue:
        cur = queue.popleft()
        if cur in seen:
            continue
        seen.add(cur)
        _, comm = table.get(cur, (0, ""))
        if cur != self_pid and _proc_is_agy(cur, comm, use_real):
            return cur
        for child in children.get(cur, ()):
            if child not in seen:
                queue.append(child)
    return None


def find_ancestor_agy_pid(
    start_pid: int | None = None,
    proc_table: dict[int, tuple[int, str]] | None = None,
) -> int | None:
    use_real = proc_table is None
    table = _read_proc_table() if use_real else proc_table
    cur = start_pid if start_pid is not None else os.getpid()
    self_pid = os.getpid()
    seen: set[int] = set()
    while cur > 1 and cur not in seen:
        seen.add(cur)
        entry = table.get(cur)
        if entry is None:
            break
        ppid, comm = entry
        if cur != self_pid and _proc_is_agy(cur, comm, use_real):
            return cur
        cur = ppid
    return None


def _tmux_base(tmux_bin: str | None = None, tmux_socket: str | None = None) -> list[str] | None:
    binary = tmux_bin or os.environ.get("TMUX_PROGRAM") or shutil.which("tmux")
    if not binary:
        return None
    if tmux_socket:
        return [binary, "-S", tmux_socket]
    return [binary]


def is_pane_alive(
    pane_id: str,
    tmux_bin: str | None = None,
    tmux_socket: str | None = None,
) -> bool:
    base = _tmux_base(tmux_bin=tmux_bin, tmux_socket=tmux_socket)
    if not base or not pane_id:
        return False
    try:
        proc = subprocess.run(
            base + ["display-message", "-p", "-t", pane_id, "#{pane_id}"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return proc.returncode == 0 and proc.stdout.strip() == pane_id


def pane_current_command(
    pane_id: str,
    tmux_bin: str | None = None,
    tmux_socket: str | None = None,
) -> str | None:
    base = _tmux_base(tmux_bin=tmux_bin, tmux_socket=tmux_socket)
    if not base or not pane_id:
        return None
    try:
        proc = subprocess.run(
            base + ["display-message", "-p", "-t", pane_id, "#{pane_current_command}"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def should_auto_exit(
    watch_pid: int | None,
    watch_pane: str | None,
    watch_socket: str | None,
    saw_agy_in_pane: bool,
) -> bool:
    if watch_pid is not None:
        return not is_pid_alive(watch_pid)
    if watch_pane:
        cmd = pane_current_command(watch_pane, tmux_socket=watch_socket)
        if cmd is None:
            return True
        if saw_agy_in_pane and "agy" not in cmd.lower():
            return True
    return False
