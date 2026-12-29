# FocusGuard (`abdo.focusguard`)

Lightweight, event-driven activity tracker, Chill Bank, and per-app reminder/timer/blocker for Hyprland and the Omarchy shell.

## Features

- **Zero-polling window tracking & pass-over filtering:** Subscribes directly to Hyprland's IPC event socket (`socket2.sock`) and Wayland `IdleMonitor` for AFK detection—no background polling loops in the daemon or QML panel. Configurable `minDwellSeconds` (default `3s`) ignores brief Alt-Tab or hover pass-overs so fleeting windows aren't logged or counted toward limits.
- **Focus vs Chill Balance & Chill Bank:** Automatically classifies apps and window titles into categories (`work` / Focus, `play`, `neutral`), tracks daily totals, and optionally lets Focus time earn Chill Bank minutes.
- **Flexible Per-App Rules (`remind` / `timer` / `block`):**
  - **Remind:** Gentle desktop notifications at configurable intervals.
  - **Timer:** Daily allowance with countdown warnings and optional enforcement when exhausted.
  - **Block:** Immediate hard block during focus sessions or scheduled windows.
- **Bar popup:** Shows chill time left, today's focus and chill time, and the window in front, with **Working / Studying / Playing / Chilling** buttons (the detected one is lit; press one to correct it, in a browser for that page), a **Focus session** with a break timer, an **Enforce limits** switch, a button to the Dashboard, and a main switch that turns everything off. Works with the mouse or the keyboard. Right-click the bar icon to show or hide the minutes (`showMinutes` in the widget settings).
- **Standalone Web Dashboard:** Click **Dashboard** in the bar popup (or run `focusguard dashboard` / `omarchy-shell focusguard dashboard`) to launch the offline, Omarchy-themed analytics web app with a 24-hour ActivityWatch-style timeline, 7d/30d trend charts, focus heatmap, distraction triggers, visual rule & category editors, Personal ML controls, and 1-click exports. The local server automatically shuts down shortly after you close the window for zero idle resource usage.
- **Personal AI model:** Decides what each window counts as, tells you why, and asks when it is not sure. It starts with basic words in English, Arabic, and Turkish, learns from every button you press, and runs only on your computer: plain Python, no downloads, under a millisecond per window. It never closes a window on its own guess.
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
3. After updating the plugin, restart the shell. The plugin stays loaded, so a plain reload keeps the old version running:
   ```bash
   omarchy restart shell
   ```

## Energy Efficiency

FocusGuard is designed for laptop battery life:

- **Event-driven daemon:** Sleeps on Hyprland's IPC socket and stdin commands, waking only when the active window changes, a timer/limit threshold is due, AFK state transitions, or once a minute to update the bar while focus or chill time is counting.
- **Zero QML background timers:** `Panel.qml` runs no periodic timers, uses zero scrolling views, and receives live state updates pushed by `Service.qml`.
- **On-demand dashboard with auto-shutdown:** The local web dashboard server only starts when opened and monitors a 15-second heartbeat from the open tab, shutting down automatically when you close it so there is zero idle CPU or memory cost.
- **Wayland-native AFK:** Uses `Quickshell.Wayland.IdleMonitor` with `respectInhibitors: true` so watching lectures or fullscreen media isn't misclassified as AFK.

## Configuration

User configuration lives at `~/.config/focusguard/config.json` (auto-created from `default-config.json` on first run and hot-reloaded automatically when edited).

```json
{
  "afkTimeoutSeconds": 180,
  "minDwellSeconds": 3,
  "enforcementMode": "enforce",
  "privacy": {
    "redactPrivateWindows": true
  },
  "studyKeywords": [
    "leetcode",
    "organic chemistry"
  ],
  "coach": {
    "focusMinutes": 50,
    "breakMinutes": 10,
    "nudgeEnabled": true,
    "nudgeMinutes": 30,
    "standEnabled": true,
    "standMinutes": 60
  },
  "ml": {
    "enabled": true,
    "confidenceThreshold": 0.72
  },
  "playBank": {
    "enabled": true,
    "mode": "ratio",
    "earnMinutesPerWorkHour": 20,
    "dailyBasePlayMinutes": 15,
    "dailyMaxPlayMinutes": 120,
    "fixedDailyPlayMinutes": 60
  },
  "categories": [
    {
      "name": "Chill > Gaming",
      "group": "play",
      "priority": 90,
      "appRegex": "(?i)^(steam|steam_app_.*|lutris|heroic|minecraft.*|retroarch|gamescope|bottles|prism.*|dolphin-emu|pcsx2|rpcs3|yuzu|ryujinx|factorio|terraria|hollow_knight.*)$",
      "titleRegex": "(?i)(steam|minecraft|valorant|counter-strike|dota|elden ring)"
    }
  ],
  "limits": [
    {
      "id": "gaming-timer",
      "name": "Gaming Limit",
      "enabled": true,
      "matchType": "category",
      "pattern": "^Chill > Gaming$",
      "mode": "timer",
      "dailyMinutes": 45,
      "usePlayBank": true,
      "schedule": null,
      "action": "close"
    }
  ]
}
```

- **`privacy.redactPrivateWindows` (default `true`):** When enabled, private/incognito browser windows are logged as `Private Window` and their page titles are never stored in history or used to train the Personal ML classifier. Toggleable in the Dashboard under **Limits & Controls**.

### Studying in Brave / YouTube

FocusGuard handles educational videos and exam prep in browsers (such as Brave on YouTube) in three layers:

1. **Built-in exam & study title detection:** Expanded title regex automatically classifies lectures, tutorials, courses, exams, and study guides as **Focus** instead of **Chill**.
2. **Custom `studyKeywords` in `config.json`:** Add plain-word keywords or course names (e.g. `"studyKeywords": ["calculus", "CS50", "final review"]`) to `~/.config/focusguard/config.json`—any matching window title is immediately counted as **Focus**.
3. **Focus session:** While one is running, pages the model is unsure about count as **Focus**. To count one whole app as focus for a while, whatever it shows, run `omarchy-shell focusguard study brave-browser 60`.

You can manage rules, categories, and `studyKeywords` visually in the standalone **Dashboard**.

## CLI & Shell IPC Usage

Control FocusGuard from a terminal or Hyprland keybinding:

```bash
# Inspect live JSON status
omarchy-shell focusguard status

# Switch global enforcement mode ("enforce" or "remind")
omarchy-shell focusguard mode remind
omarchy-shell focusguard mode enforce

# Override current window classification ("working", "studying", "playing", "chilling", "focus", "chill", "neutral", or "auto")
omarchy-shell focusguard override focus
omarchy-shell focusguard override auto

# Start a timed Study Session (per-app focus override; defaults to active app & 60 minutes)
omarchy-shell focusguard study "" 60
omarchy-shell focusguard study brave-browser 90

# Everything on or off (also: toggle)
omarchy-shell focusguard power off

# Focus session: start (with the saved lengths), stop, extend, dismiss
omarchy-shell focusguard session start

# Launch the standalone Dashboard Web App
omarchy-shell focusguard dashboard

# Clear stored history and/or reset the Personal ML model
focusguard clear --today     # Clear today's tracked activity only
focusguard clear --history   # Clear all activity history (keeps AI model)
focusguard clear --model     # Reset Personal ML model only (keeps history)
focusguard clear --all       # Clear all activity history and reset AI model
```

## Focus Sessions and Reminders

Pick a focus length and a break length in the popup and press **Start**. The countdown runs while you focus and pauses while you are on chill or away, so 50 minutes means 50 minutes of focus. Then FocusGuard tells you to get up, times the break, and calls you back.

Outside a session it speaks up in two cases: 30 minutes at the PC without focus, and 60 minutes at the PC without a pause. Change the times or switch either off in **Dashboard > Limits & Controls**.

Each reminder has its own gentle sound. Volume, on/off, and a button to hear each one are in the same place, and Do Not Disturb keeps them quiet. Each sound output (speakers, headphones, Bluetooth) remembers its own volume: set it once while that output is in use.

Two sound profiles are built in, *Gentle* and *Airplane*. For your own, put sound files named `break`, `resume`, `nudge`, `stand`, `drift`, `warn`, and `limit` (`.wav`, `.ogg`, or `.flac`) in `~/.config/focusguard/sounds/<name>/`; any that are missing use the gentle one.

Restarting the bar does not stop a session or reset a counter.

Reminders wait while something is fullscreen or Do Not Disturb is on. The computer sleeping counts as time away.

Every reminder is stored with what came of it. It counts as followed when you do what it asked within 10 minutes at the PC (5 for drifting), and as ignored otherwise.

## How a Window Is Decided

1. Private windows are hidden and not counted.
2. Your own label for that page or window. A running `study` command comes before labels made earlier.
3. Your `studyKeywords`.
4. App rules: an editor is focus and a game is chill, whatever the title.
5. The model, which weighs the words of the title, your past labels, and any matching title rule. Below the confidence threshold it falls back to the rule, or leaves the time uncounted and asks you.

Try it from a terminal: `focusguard test-match brave-browser "Hash Tables Lecture 4 - YouTube"`.

## Standalone Dashboard Web App & Personal AI Model

Click **Dashboard** in the FocusGuard bar popup (or run `omarchy-shell focusguard dashboard`) to open the full desktop analytics view:

- **Overview & Charts:** Range switcher (`Today` / `7 Days` / `30 Days`), KPI cards (Focus, Chill, Focus %, Chill Bank, Longest Focus Streak), an interactive **24-Hour Swimlane Timeline** with hover tooltips, **Daily Trend Stacked Bar Chart**, **Category Donut Chart**, and searchable **Top Apps & Top Window Titles**.
- **Insights & AI Model:** **24-Hour Focus Heatmap**, **Distraction Triggers**, and the **Personal AI Model** card (your labels, self-check, on/off, confidence threshold, top learned words, a box to try titles, reset, and the **Review & Teach** queue, most uncertain time first).
- **Limits & Controls:** Visual editor for global enforcement mode, pass-over delay (`minDwellSeconds` — ignore windows/tabs hovered or passed over briefly), private/incognito window title redaction (`privacy.redactPrivateWindows`), Chill Bank settings, `studyKeywords` chips, and per-app/category limit rules (with schedules and modes).
- **Categories:** Visual editor for priority-ordered regex categories (`appRegex`, `titleRegex`, group, ambiguous flag).
- **Export & Data:** 1-click downloads for ActivityWatch JSON (`aw-json`) and CSV across Today, 7 Days, 30 Days, or All history, plus safe 2-click **Clear Data** controls (Clear Today's History, Clear All Activity History, Reset AI Model Only, or Clear History & AI Model).

## ActivityWatch JSON & CSV Export

Open the **Dashboard → Export & Data** tab, pick your range (`Today`, `7 Days`, `30 Days`, or `All`), and download:

- **ActivityWatch JSON (`aw-json`)** — writes an ActivityWatch-compatible bucket JSON file (`aw-watcher-window` event schema) so you can import your history into ActivityWatch or external analytics tools.
- **CSV (`csv`)** — writes a flat spreadsheet-ready CSV of tracked window intervals.

## License

MIT — see [LICENSE](LICENSE).
