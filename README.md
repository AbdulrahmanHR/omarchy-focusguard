# FocusGuard (`abdo.focusguard`)

Lightweight, event-driven activity tracker, Play Bank, and per-app reminder/timer/blocker for Hyprland and the Omarchy shell.

## Features

- **Zero-polling window tracking & pass-over filtering:** Subscribes directly to Hyprland's IPC event socket (`socket2.sock`) and Wayland `IdleMonitor` for AFK detection—no background polling loops in the daemon or QML panel. Configurable `minDwellSeconds` (default `4s`) ignores brief Alt-Tab or hover pass-overs so fleeting windows aren't logged or counted toward limits.
- **Productivity vs Play Balance & Play Bank:** Automatically classifies apps and window titles into categories (`work` / Productivity, `play`, `neutral`), tracks daily totals, and optionally lets Productivity time earn Play Bank minutes.
- **Flexible Per-App Rules (`remind` / `timer` / `block`):**
  - **Remind:** Gentle desktop notifications at configurable intervals.
  - **Timer:** Daily allowance with countdown warnings and optional enforcement when exhausted.
  - **Block:** Immediate hard block during focus sessions or scheduled windows.
- **Compact Quick-Control Bar Popup:** A sleek, zero-tab, zero-scroll Omarchy bar popup (with a focus target `󰓾` bar icon; right-click the bar icon to toggle the inline Play Bank minutes label, or configure `showMinutes` in bar widget settings) shows today's **Productivity %**, **Play Bank** remaining, Productivity vs Play balance bar, active window & category, 1-click **`Productivity` | `Play` | `Auto`** override, 1-hour **Study Session** toggle, alert snoozing, and global **`Enforce` / `Remind`** mode switch—with instant access to the full Dashboard.
- **Standalone Web Dashboard:** Click **Dashboard** or **Rules & Analytics →** in the bar popup (or run `focusguard dashboard` / `omarchy-shell focusguard dashboard`) to launch the offline, Omarchy-themed analytics web app with a 24-hour ActivityWatch-style timeline, 7d/30d trend charts, focus heatmap, distraction triggers, visual rule & category editors, Personal ML controls, and 1-click exports. The local server automatically shuts down shortly after you close the window for zero idle resource usage.
- **Local Self-Training Personal ML Classifier:** Learns from your window titles and 1-click **Review & Teach** corrections completely offline (no cloud APIs) to classify ambiguous browser tabs (like YouTube study vs. entertainment), with configurable confidence threshold, top learned words, and a live classifier sandbox.
- **Private / Incognito Window Redaction:** Enabled by default (`privacy.redactPrivateWindows: true`). Detects private/incognito browser windows and logs them as `Private Window`—never saving page titles to history or training the Personal ML model on them.
- **ActivityWatch-Compatible Export:** Export Today, 7-Day, 30-Day, or All-time activity to ActivityWatch JSON (`aw-json`) or CSV (`csv`).
- **Shell IPC Integration:** Query status, open the dashboard, or toggle modes from Hyprland keybindings or scripts via `omarchy-shell focusguard ...`.

## Installation

1. Copy or clone the plugin folder into your Omarchy plugins directory:
   ```bash
   ~/.config/omarchy/plugins/abdo.focusguard/
   ```
2. Validate and add the widget to your bar:
   ```bash
   omarchy plugin validate ~/.config/omarchy/plugins/abdo.focusguard
   omarchy bar put abdo.focusguard --section right
   ```
3. Reload plugins if needed:
   ```bash
   omarchy-shell shell reloadPlugins
   ```

## Energy Efficiency

FocusGuard is designed for laptop battery life:

- **Event-driven daemon:** Sleeps on Hyprland's IPC socket and stdin commands, waking only when the active window changes, a timer/limit threshold is due, or AFK state transitions.
- **Zero QML background timers:** `Panel.qml` runs no periodic timers, uses zero scrolling views, and receives live state updates pushed by `Service.qml`.
- **On-demand dashboard with auto-shutdown:** The local web dashboard server only starts when opened and monitors a 15-second heartbeat from the open tab, shutting down automatically when you close it so there is zero idle CPU or memory cost.
- **Wayland-native AFK:** Uses `Quickshell.Wayland.IdleMonitor` with `respectInhibitors: true` so watching lectures or fullscreen media isn't misclassified as AFK.

## Configuration

User configuration lives at `~/.config/focusguard/config.json` (auto-created from `default-config.json` on first run and hot-reloaded automatically when edited).

```json
{
  "afkTimeoutSeconds": 180,
  "minDwellSeconds": 4,
  "enforcementMode": "enforce",
  "privacy": {
    "redactPrivateWindows": true
  },
  "studyKeywords": ["leetcode", "organic chemistry", "midterm"],
  "playBank": {
    "enabled": true,
    "workMinutesPerPlayMinute": 2,
    "dailyBaseMinutes": 15,
    "maxDailyMinutes": 120
  },
  "categories": [
    { "name": "Coding", "group": "work", "apps": ["code", "nvim", "kitty", "ghostty", "alacritty"] },
    { "name": "Gaming", "group": "play", "apps": ["steam", "lutris", "heroic"] }
  ],
  "rules": [
    {
      "id": "youtube-timer",
      "name": "YouTube",
      "match": "YouTube",
      "mode": "timer",
      "dailyMinutes": 30,
      "enabled": true
    }
  ]
}
```

- **`privacy.redactPrivateWindows` (default `true`):** When enabled, private/incognito browser windows are logged as `Private Window` and their page titles are never stored in history or used to train the Personal ML classifier. Toggleable in the Dashboard under **Limits & Controls**.

### Studying in Brave / YouTube

FocusGuard handles educational videos and exam prep in browsers (such as Brave on YouTube) in three layers:

1. **Built-in exam & study title detection:** Expanded title regex automatically classifies lectures, tutorials, courses, exams, and study guides as **Productivity** instead of **Play**.
2. **Custom `studyKeywords` in `config.json`:** Add plain-word keywords or course names (e.g. `"studyKeywords": ["calculus", "CS50", "final review"]`) to `~/.config/focusguard/config.json`—any matching window title is immediately counted as **Productivity**.
3. **1-click Study Session (1h) per-app override:** Click **Start 1h Study Session** in the bar popup's Now Focusing card (or run `omarchy-shell focusguard study`) to treat that entire app (e.g. `brave-browser`) as **Productivity** for 60 minutes, even when switching tabs or Alt-Tabbing. Click **End** at any time to clear it early.

You can manage rules, categories, and `studyKeywords` visually in the standalone **Dashboard**.

## CLI & Shell IPC Usage

Control FocusGuard from a terminal or Hyprland keybinding:

```bash
# Inspect live JSON status
omarchy-shell focusguard status

# Switch global enforcement mode ("enforce" or "remind")
omarchy-shell focusguard mode remind
omarchy-shell focusguard mode enforce

# Override current window classification ("productivity", "work", "play", "neutral", or "auto")
omarchy-shell focusguard override productivity
omarchy-shell focusguard override auto

# Start a timed Study Session (per-app productivity override; defaults to active app & 60 minutes)
omarchy-shell focusguard study "" 60
omarchy-shell focusguard study brave-browser 90

# Launch the standalone Dashboard Web App
omarchy-shell focusguard dashboard

# Clear stored history and/or reset the Personal ML model
focusguard clear --today     # Clear today's tracked activity only
focusguard clear --history   # Clear all activity history (keeps AI model)
focusguard clear --model     # Reset Personal ML model only (keeps history)
focusguard clear --all       # Clear all activity history and reset AI model
```

## Standalone Dashboard Web App & Personal ML Classifier

Click **Dashboard** or **Rules & Analytics →** in the FocusGuard bar popup (or run `omarchy-shell focusguard dashboard`) to open the full desktop analytics view:

- **Overview & Charts:** Range switcher (`Today` / `7 Days` / `30 Days`), KPI cards (Productivity, Play, Productivity %, Play Bank, Longest Focus Streak), an interactive **24-Hour Swimlane Timeline** with hover tooltips, **Daily Trend Stacked Bar Chart**, **Category Donut Chart**, and searchable **Top Apps & Top Window Titles**.
- **Insights & AI Model:** **24-Hour Focus Heatmap**, **Distraction Triggers**, and the local **Personal ML Classifier** card (example counts, enable/disable toggle, confidence threshold slider, top learned Productivity/Play word chips, live title classifier sandbox, reset button, and 1-click **Review & Teach** queue that can relabel history).
- **Limits & Controls:** Visual editor for global enforcement mode, pass-over delay (`minDwellSeconds` — ignore windows/tabs hovered or passed over briefly), private/incognito window title redaction (`privacy.redactPrivateWindows`), Play Bank settings, `studyKeywords` chips, and per-app/category limit rules (with schedules and modes).
- **Categories:** Visual editor for priority-ordered regex categories (`appRegex`, `titleRegex`, group, ambiguous flag).
- **Export & Data:** 1-click downloads for ActivityWatch JSON (`aw-json`) and CSV across Today, 7 Days, 30 Days, or All history, plus safe 2-click **Clear Data** controls (Clear Today's History, Clear All Activity History, Reset AI Model Only, or Clear History & AI Model).

## ActivityWatch JSON & CSV Export

Open the **Dashboard → Export & Data** tab, pick your range (`Today`, `7 Days`, `30 Days`, or `All`), and download:

- **ActivityWatch JSON (`aw-json`)** — writes an ActivityWatch-compatible bucket JSON file (`aw-watcher-window` event schema) so you can import your history into ActivityWatch or external analytics tools.
- **CSV (`csv`)** — writes a flat spreadsheet-ready CSV of tracked window intervals.

## License

MIT — see [LICENSE](LICENSE).
