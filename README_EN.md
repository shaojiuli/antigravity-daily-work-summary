# Antigravity Daily Work Summary

English Documentation | [中文说明](./README.md)

A lightweight **Antigravity** plugin for automated, incremental daily work summaries—featuring logical-day boundaries across late-night sessions, missed-run catch-up, **Brief / Detailed / Weekly / Monthly** timeline views, dual **JSON + Markdown** storage, an instant-load side-pane UI, and a full browser Web view.

> All screenshots in this README were generated with **synthetic mock data** and contain no personal conversations or private paths.

---

## Screenshots

![Animated Demo Preview](docs/demo-preview.gif)

### Browser View · Detailed Daily Report (Light Mode)
![Browser Detailed Report Light](docs/demo-web-detail-light.png)

### Browser View · Brief Daily Report (Dark Mode)
![Browser Brief Report Dark](docs/demo-web-brief-dark.png)

### Browser View · Weekly Report
![Browser Weekly Report](docs/demo-web-weekly-light.png)

### Antigravity Side-Pane Panel
<p align="left">
  <img src="docs/demo-plugin-panel.png" alt="Plugin Side Pane" width="380" />
</p>

---

## Key Features

- **Incremental Summaries & Startup Catch-Up**: Tracks a watermark timestamp to extract only new conversations since the last run. Runs on a configurable schedule (e.g., `09:00`), automatically checks for missed runs 3s after plugin startup, and **strictly caps catch-up to the expired schedule window** without prematurely sweeping in today's ongoing chats.
- **Logical-Day Boundaries**: Configurable sleep-gap threshold (e.g., `4` hours) and dawn cutoff keep late-night sessions grouped under the previous working day.
- **Four Timeline Views**:
  - **Detailed Daily**: Per-conversation cards showing staged multi-line summaries, project badge, active turn count, time range, multi-day span, and `archived` / `deleted` / `edited` badges.
  - **Brief Daily**: Concise day-level overview generated from the day's most active conversations, with a one-click per-day `↻` regenerate button.
  - **Weekly / Monthly**: Aggregates daily brief summaries into `weekly-YYYY-WXX.md` and `monthly-YYYY-MM.md`, with optional **automatic weekly summary** when entering a new ISO week.
  - **Conversation & Project Drill-Down**: Right-click any project tag or sidebar group to open a project-only timeline; empty day gaps collapse cleanly along the timeline axis with compact `间隔 N 天` markers.
- **Real-Time Search & Theme Toggle**: Multi-keyword space-separated filtering with live match highlighting (`Ctrl+K` to focus, `Esc` to clear) across titles, projects, summaries, and dates. Includes `Auto / Dark / Light` theme switching.
- **Inline Editing & Original Backup**: Double-click any daily, brief, weekly, or monthly card to edit inline. Original AI-generated text is backed up for side-by-side comparison and one-click restore, synced immediately to Markdown.
- **Independent Prompts & Display Toggles**:
  - Customize four separate prompt templates (conversation summary, daily brief, weekly report, and daily closing quote) right in the inline settings view.
  - Toggle closing-quote visibility **independently** for Detailed Daily and Brief Daily views via the quick pill inside the search bar.
- **Dual Model Backends**: Run via **Antigravity built-in conversations** (with selectable model & thinking effort, plus optional auto-archive of summary threads) or silently via any **OpenAI-compatible API**.
- **Instant-Load Architecture & Cross-Pane Notifications**: The Node.js Sidecar renders immediately from cached JSON without blocking on transcript scans. Whenever a summary or historical backfill finishes in the background, both the side pane and browser view auto-refresh with a floating toast notification.
- **Historical Backfill**: Backfill unsummarized conversations from the past N days or check **All History** without advancing the forward watermark.

---

## Quick Install

**Windows (PowerShell):**

```powershell
$p = "$env:USERPROFILE\.gemini\config\plugins\daily-work-summary"; git clone https://github.com/shaojiuli/antigravity-daily-work-summary.git $p; Copy-Item "$p\config.example.json" "$p\config.json"
```

**macOS / Linux (Bash):**

```bash
p="$HOME/.gemini/config/plugins/daily-work-summary" && git clone https://github.com/shaojiuli/antigravity-daily-work-summary.git "$p" && cp "$p/config.example.json" "$p/config.json"
```

Then enable **Daily Work Summary** in Antigravity's **Plugins** manager (requires Python 3 standard library + Node.js, no `pip install` needed).

---

## Detailed Setup & Usage

### 1. Place the Plugin

Copy this repository into your Antigravity plugins directory:

- **Windows**: `%USERPROFILE%\.gemini\config\plugins\daily-work-summary\`
- **macOS / Linux**: `~/.gemini/config/plugins/daily-work-summary/`

### 2. Configure

Copy `config.example.json` to `config.json` and adjust as needed:

- `storage_root`: Root folder where `DailyWorkSummary/` will be created automatically to hold `summaries_store.json` and all `.md` reports.
- `target_hour` / `target_minute`: Daily scheduled run time.
- `api_provider`: `antigravity` (default) or `openai`.

### 3. Requirements

- **Node.js** (runs the lightweight Web UI sidecar)
- **Python 3** (standard library only—no `pip install` required)
- Optional: set `DWS_PYTHON` environment variable to point to a specific Python interpreter.

### 4. Launch

Enable **Daily Work Summary** in Antigravity's **Plugins** manager. Open the side pane for quick daily access, or click **🌐 网页版** to launch the full project-tree timeline in your default browser.

You can also invoke `/daily-summary` in chat to trigger an early summary without polluting your current conversation context.

---

## Repository Layout

```text
daily-work-summary/
├── plugin.json                 # Antigravity plugin manifest
├── daily_summary.py            # Incremental extractor, logical-day engine, MD exporter & period rollups
├── config.example.json         # Configuration template (copy to config.json)
├── sidecars/
│   └── panel/
│       ├── sidecar.json        # Sidecar entrypoint config
│       ├── main.mjs            # Lightweight HTTP API & 10-min background scheduler
│       └── index.html          # Shared single-file UI for side pane & browser view
├── skills/
│   └── daily-summary/
│       └── SKILL.md            # /daily-summary skill definition
└── docs/                       # Synthetic mock-data UI screenshots
```

---

## Privacy & Safety

- Common secret patterns are redacted during transcript extraction.
- Plugin-owned summary conversations (`daily-work-summary*`) are automatically excluded from extraction and sidebar listings.
- `.gitignore` excludes `config.json`, `summaries_store.json`, `state.json`, and generated personal reports.

## License

[MIT License](./LICENSE)
