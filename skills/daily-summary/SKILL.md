---
name: daily-summary
description: Trigger an incremental daily work summary in a separate background conversation without polluting the current conversation context. Use when the user invokes /daily-summary or asks to run an early/manual daily summary.
---

# Daily Work Summary (Zero-Context-Pollution Trigger)

When the user asks to run an early/manual daily work summary (or invokes `/daily-summary`), **do NOT read `latest_digest.md` or `transcript.jsonl` into the current conversation** so the current context stays clean.

- If the user wants to **immediately trigger an early summary** via command, run:

```bash
python "<PLUGIN_ROOT>/daily_summary.py" --force
```

(On macOS/Linux, use `python3` if needed; replace `<PLUGIN_ROOT>` with your installed plugin directory, typically `~/.gemini/config/plugins/daily-work-summary`.)

- If the terminal sandbox blocks loopback HTTP (`ANTIGRAVITY_LS_ADDRESS`), re-run that single command outside the sandbox.
- If the user asks to *view* today's summary in text, read `<storage_root>/DailyWorkSummary/<YYYY-MM-DD>.md` directly.
