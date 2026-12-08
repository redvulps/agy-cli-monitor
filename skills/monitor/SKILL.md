---
name: monitor
description: >-
  Toggle or control the persistent terminal sidebar monitor for Antigravity CLI
  usage, token cache analytics, quotas, and USD cost tracking. Invoke via /monitor.
---

# Antigravity CLI Sidebar Monitor (`/monitor`)

Use this skill when the user invokes `/monitor` or `/agy-cli-monitor:monitor`
(with optional arguments such as `open`, `close`, `toggle`, `status`, `left`,
`right`, `width <N>`, or `tab <1-4>`).

## Procedure

1. Resolve the plugin root from this skill file's path (`<plugin_root>/skills/monitor/SKILL.md`,
   defaulting to `~/.gemini/config/plugins/agy-cli-monitor`) and run the toggle script,
   forwarding any user arguments and passing the active conversation ID when available:

```bash
python3 ~/.gemini/config/plugins/agy-cli-monitor/bin/agy-monitor-toggle --conversation "$ANTIGRAVITY_CONVERSATION_ID" <args>
```

2. Report the script's one-line result directly to the user.
