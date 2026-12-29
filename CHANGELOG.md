# Changelog

All notable changes to FocusGuard (`abdo.focusguard`) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-29

### Added
- **Standalone Dashboard Web App (`bin/focusguard-dashboard.py`, `web/`):** Launches via `omarchy-launch-webapp` (with 45s heartbeat-driven auto-shutdown for zero idle resource usage), parses Omarchy's active `colors.toml` theme, renders offline SVG charts (24-hour swimlane timeline, daily trend stacked bars, category donut, 24-hour focus heatmap), and provides visual editors for limit rules, categories, Play Bank, and `studyKeywords`.
- **Local Personal ML Classifier (`bin/focusguard_ml.py`):** Offline Multinomial Naive Bayes classifier backed by SQLite (`ml_examples`), learning from user overrides and Dashboard **Review & Teach** corrections to disambiguate mixed-use titles (such as YouTube study vs. entertainment), with configurable confidence threshold, top learned token chips, live test sandbox, and `focusguard ml` CLI commands.
- **Pass-Over Debounce (`minDwellSeconds`):** Configurable dwell window (default `4s`) in the daemon so rapid Alt-Tab or hover pass-overs are neither logged nor counted toward limits.
- **Private / Incognito Redaction (`privacy.redactPrivateWindows`):** Enabled by default; normalizes private/incognito window titles to `Private Window` at ingress so page titles are never stored in SQLite or fed into ML training.
- **Data Clearing Controls:** Added `focusguard clear` (`--today`, `--history`, `--model`, `--all`) and safe 2-click inline clear controls in the Dashboard.
- **Study Sessions:** Added timed per-app Productivity overrides (1-hour **Study Session** in the UI and `omarchy-shell focusguard study` IPC command).

### Changed
- Standardized user-facing `work` terminology to **Productivity** across the bar panel, Dashboard, and CLI.
- Polished the bar widget and tabbed popup UI (`Panel.qml`) while preserving zero QML background timers.

## [1.0.0] - 2026-12-28

### Added
- Initial publishable Omarchy plugin (`service` + `bar-widget`) for Hyprland.
- Event-driven Hyprland IPC (`socket2.sock`) activity tracking with `selectors.DefaultSelector` and Wayland `IdleMonitor` AFK detection (`respectInhibitors: true`).
- SQLite WAL storage (`~/.local/share/focusguard/activity.db`) with priority-ordered regex classification, Play Bank calculation, and per-rule `remind` / `timer` / `block` enforcement.
- CLI utility (`bin/focusguard`), Shell IPC target (`focusguard`), and ActivityWatch JSON (`aw-json`) / CSV export.
