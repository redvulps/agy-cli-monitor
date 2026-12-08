<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="agy-cli-monitor logo">
</p>

# agy-cli-monitor

A terminal sidebar for monitoring Antigravity CLI (`agy`) usage, token cache efficiency, quotas, and estimated API-equivalent USD costs. It is written purely with the Python 3 standard library, so there are no pip dependencies, no virtualenvs, and no build steps.

The monitor opens next to `agy` in a `tmux` split pane (or as a floating `tmux` popup if you want zero terminal reflow) and leaves your `agy` `/statusline` untouched.

This project was inspired by [antigravity-usage-monitor](https://github.com/yuhuan-dev/antigravity-usage-monitor), adapting the idea of real-time token, cache, quota, and cost visibility into a persistent terminal sidebar for CLI-first workflows.

## What it tracks

- **Live view (Tab 1)**: active model and agent state, context window bar, estimated session/today/all-time USD cost, prompt cache savings, burn rate ($/h and tokens/min), cache hit rate, uncached vs cached token counts, a 4-row cost-per-step chart, and account quota buckets (`Gemini 5h`, `Gemini 7d`, `Cl/GPT 5h`, `Cl/GPT 7d`).
- **Steps view (Tab 2)**: scrollable per-step log showing timestamp, fresh input tokens, cache hit percentage, output tokens, step cost, and flags (`C` when context compaction is detected, `S` when the step invoked a subagent).
- **Models view (Tab 3)**: cost and token breakdown per model, toggleable between the current session and all-time history.
- **History view (Tab 4)**: today, 7-day, 30-day, and all-time totals, a 4-row 30-day daily cost chart, and a session picker so you can inspect past conversations or return to auto-follow mode.

## How it works

1. **Zero-token slash command**: invoking `/agy-cli-monitor:monitor` inside `agy` is intercepted by a `PreInvocation` hook before the request reaches the model, so toggling the sidebar does not spend tokens.
2. **Local data sources**:
   - Incremental parsing of `transcript.jsonl` files under `~/.gemini/antigravity-cli/brain/` for exact uncached input, cache read, and output token counts.
   - Lifecycle hooks (`hooks.json`) for live `working` / `idle` state and turn latency (TPS).
   - Background polling of `agy --log-file /dev/null usage --json` every 60 seconds for quota limits and reset countdowns.
   - Persistent local history stored in SQLite (WAL mode) at `~/.local/share/agy-monitor/usage.db`.
3. **Automatic cleanup**: when opened alongside `agy`, the sidebar watches the parent `agy` process (and pane) and closes automatically when you exit `agy`.

## Requirements

- Antigravity CLI (`agy`)
- Python 3
- `tmux` (for the sidebar split pane and floating popup; `bin/agy-monitor` also runs standalone in any terminal)

## Installation

Clone the repository and link it into `~/.gemini/config/plugins/agy-cli-monitor`:

```bash
git clone https://github.com/redvulps/agy-cli-monitor.git
cd agy-cli-monitor
./install.sh --install-plugin
```

Restart `agy`, then run `/agy-cli-monitor:monitor`.

### Optional tmux keybindings

If you want to toggle the monitor without adding any command to the `agy` chat log, add these bindings to your `~/.config/tmux/tmux.conf`:

```tmux
bind-key M run-shell "~/.gemini/config/plugins/agy-cli-monitor/bin/agy-monitor-toggle"
bind-key P run-shell "~/.gemini/config/plugins/agy-cli-monitor/bin/agy-monitor-toggle popup"
```

## Usage

Inside `agy`:

- `/agy-cli-monitor:monitor` toggles the persistent right sidebar.
- `/agy-cli-monitor:monitor popup` opens a floating overlay on the right without resizing the `agy` pane (press `q` or `Esc` to close).
- `/agy-cli-monitor:monitor open`, `close`, or `status` controls the pane explicitly.
- `/agy-cli-monitor:monitor tab 2` switches tabs remotely without leaving `agy`.
- `/agy-cli-monitor:monitor left width 50` opens on the left side with a custom width.
- `/agy-cli-monitor:monitor open lang ptbr` opens in a specific language.

Standalone CLI:

```bash
./bin/agy-monitor                          # interactive TUI
./bin/agy-monitor --once --width 44        # render a single frame and exit
./bin/agy-monitor --json                   # print computed metrics as JSON
```

## Interacting with panels 1-4

Because the sidebar runs in its own `tmux` pane without stealing focus from `agy`, you can navigate it in three ways:

1. Move focus to the sidebar pane (`Prefix + Right` or `Prefix + o`), use the keyboard shortcuts below, and jump back to `agy` with `Prefix + Left` or `Prefix + ;`.
2. With `set -g mouse on` in `tmux.conf`, click directly on any tab in the tab bar or use the mouse wheel to scroll.
3. Switch tabs remotely from `agy` with `/agy-cli-monitor:monitor tab 1` through `4`.

### Keyboard shortcuts

- `1` to `4` or `Tab` / `Left` / `Right`: switch tabs
- `j` / `k` or `Up` / `Down`: scroll content or move through sessions
- `Enter` (in History): pin the selected session
- `f`: return to `AUTO` follow mode
- `p` (in Models): switch between current session and global totals
- `l`: cycle UI language and save preference
- `r`: force an immediate sync
- `q` or `Esc`: close the monitor

## Languages

Built-in support for English (`en`), Brazilian Portuguese (`pt-BR` / `ptbr`), Spanish (`es`), Japanese (`ja` / `jp`), and Simplified Chinese (`zh` / `cn`), with proper CJK double-width terminal cell clipping.

Language resolution order:

1. `--lang` flag
2. `AGY_MONITOR_LANG` environment variable
3. Saved preference from pressing `l` in the TUI (`~/.local/share/agy-monitor/prefs.json`)
4. System `LC_ALL` / `LC_MESSAGES` / `LANG`
5. Default fallback: `en`

## Custom pricing and context windows

Default API-equivalent token prices (USD per 1M tokens) and context window limits live in `config/default_pricing.json`. To override any model, create `~/.config/agy-monitor/pricing.json`:

```json
{
  "gemini-4-neon": {
    "input": 3.00,
    "cache_read": 0.30,
    "output": 15.00,
    "context_window": 1000000
  }
}
```

## Development and tests

Run the unit test suite (standard library `unittest`, no extra packages needed):

```bash
python3 -m unittest discover -s tests -v
```

Validate the Antigravity plugin manifest, hooks, skill, and marketplace catalog:

```bash
agy plugin validate . --strict --json
agy plugin validate marketplace.json --strict --json
agy plugin validate https://github.com/redvulps/agy-cli-monitor --strict --json
```

## License

MIT. See [LICENSE](LICENSE).
