# FocusGuard (`abdo.focusguard`)

Lightweight, event-driven activity tracker, Chill Bank, and per-app reminder/timer/blocker for Hyprland and the Omarchy shell.

## Features

- **Zero-polling window tracking & pass-over filtering:** Subscribes directly to Hyprland's IPC event socket (`socket2.sock`) and Wayland `IdleMonitor`—no background polling loops in the daemon or QML panel. Configurable `minDwellSeconds` (default `3s`) ignores brief Alt-Tab or hover pass-overs so fleeting windows aren't logged or counted toward limits.
- **Focus vs Chill Balance & Chill Bank:** Automatically sorts apps and window titles into Focus, Chill, or not counted, tracks daily totals, and optionally lets Focus time earn Chill Bank minutes.
- **Ten activities in three groups:** Coding, Writing, Studying, Working (Focus); Gaming, Watching, Browsing (Chill); Messaging, Worship, Errands (tracked, not counted). Add your own, rename them, or remove the ones you do not use.
- **Flexible Per-App Rules (`remind` / `timer` / `block`):**
  - **Remind:** Gentle desktop notifications at configurable intervals.
  - **Timer:** Daily allowance with countdown warnings and optional enforcement when exhausted.
  - **Block:** Immediate hard block during focus sessions or scheduled windows.
  - No window is closed without a word: if a limit has not warned you about the time you have now, it says so and leaves five minutes to save. So does a block for a window that was open before it began. A limit that you switch off and on again leaves one minute, once in half an hour.
- **Bar popup:** Shows chill time left, today's focus and chill time, and the window in front, with a button for each of your activities (the detected one is lit; press one to correct it, in a browser for that page), a **Focus session** with a break timer, an **Enforce limits** switch, a button to the Dashboard, and a main switch that turns everything off. Works with the mouse or the keyboard. Right-click the bar icon to show or hide the minutes (`showMinutes` in the widget settings).
- **Dashboard:** Click its button in the popup (or run `focusguard dashboard`) for a local web app in your Omarchy theme: how today is going, trends, teaching, every setting, and the main switch. The server shuts down shortly after you close the window.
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
- **Knows watching from away:** When keyboard, mouse, and gamepad go quiet, FocusGuard checks whether a video is playing on screen or you are in a call. If so, the time still counts. If not, or if the screen is locked, you are away from your last input on. It never uses the camera or listens to the microphone, and it looks only while you are idle.

## Configuration

User configuration lives at `~/.config/focusguard/config.json` (auto-created from `default-config.json` on first run and hot-reloaded automatically when edited). If there is a mistake in it after a restart, limits only remind until it is corrected.

```json
{
  "afkTimeoutSeconds": 180,
  "presence": {
    "detectWatching": true,
    "maxWatchMinutes": 120
  },
  "minDwellSeconds": 3,
  "enforcementMode": "enforce",
  "warningsMinutes": [5, 1],
  "limitRepeatMinutes": 10,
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
    "standMinutes": 60,
    "driftEnabled": true,
    "driftMinutes": 2,
    "driftAgainMinutes": 10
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

- **`privacy.redactPrivateWindows` (default `true`):** When enabled, private/incognito browser windows are logged as `Private Window` and their page titles are never stored in history or used to train the Personal ML classifier. Toggleable in **Dashboard > Settings > Tracking**.
- **`presence`:** `detectWatching` counts a playing video or a call as being here. `maxWatchMinutes`: with no input for this long you count as away even if a video is playing; `0` means no maximum. `afkTimeoutSeconds` is how long without input before FocusGuard looks.
- **`warningsMinutes`:** how many minutes before a limit runs out you are warned. The Dashboard sets two; in the file you can have up to ten. With `[]` there is no warning ahead, only the notice when it is used up, and five minutes to save. If you earn time back after a warning, there is one more, a minute before the end.
- **`limitRepeatMinutes`:** how often a used-up limit that only reminds does so again, up to `1440`; `0` means once a day. Limits that close a window are not affected.
- **`coach`:** `driftMinutes` (1 to 30) is how much chill in a session brings the drift reminder, and `driftAgainMinutes` (5 to 60) the least time between two of them.

All times for notifications are in **Dashboard > Settings > Notifications**.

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

# Override current window classification (an activity such as "studying" or "gaming", or "focus", "chill", "neutral", "auto")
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

# Your activity labels
focusguard labels                                 # List them, with the removed ones (--json for scripts)
focusguard labels add "Thesis" --group focus      # Or chill, or neutral
focusguard labels rename coding "Programming"     # By name or id; "" gives a built-in label its own name back
focusguard labels remove writing --into Thesis    # Its time counts as Thesis from now on
focusguard labels restore writing                 # Back, with its past time
```

## Your Own Labels

FocusGuard starts with ten activity labels. Change them in the **Dashboard** or with `focusguard labels`; the popup shows the ones you have:

- **Add** labels, up to six in each group with the built-in ones. The group (Focus, Chill, or Not counted) stays as it is; to change it, remove the label and add it again.
- **Rename** any label. Limits and history follow.
- **Remove** any label, as long as Focus and Chill keep one each. Nothing is deleted: you choose which label its time counts as, and putting it back brings its past time and learning back.

Apps you labelled with it follow along, and get it back too. A label that a limit or a matching rule uses cannot be removed until you change that. If a removal brings time into a limit that closes windows, you are warned and get five minutes first.

Your changes are in `"activities"` in `config.json`. To limit a label of your own, choose it in the Dashboard, or use its id from `focusguard labels` as the pattern of a rule with `"matchType": "group"`.

## Focus Sessions and Reminders

Pick a focus length and a break length in the popup and press **Start**. The countdown runs while you focus and pauses while you are on chill or away, so 50 minutes means 50 minutes of focus. Then FocusGuard tells you to get up, times the break, and calls you back.

Outside a session it speaks up in two cases: 30 minutes at the PC without focus, and 60 minutes at the PC without a pause. In a session it reminds you once each time you drift to chill for 2 minutes, at most every 10 minutes. Change the times or switch any of them off in **Dashboard > Settings > Notifications**. Watching a film counts as sitting; the reminder to get up waits until fullscreen ends.

Each reminder has its own gentle sound. Volume, on/off, and a button to hear each one are in **Dashboard > Settings > Sounds**, and Do Not Disturb keeps them quiet. Each sound output (speakers, headphones, Bluetooth) remembers its own volume: set it once while that output is in use.

Five sound profiles are built in: *Gentle*, *Airplane*, *Military* (drum, bugle, and radio signals), *Military with voice* (short orders shouted over a field radio), and *Nature documentary*. For your own, put sound files named `break`, `resume`, `nudge`, `stand`, `drift`, `warn`, and `limit` (`.wav`, `.ogg`, or `.flac`) in `~/.config/focusguard/sounds/<name>/`; any that are missing use the gentle one.

Restarting the bar does not stop a session or reset a counter.

Reminders wait while something is fullscreen or Do Not Disturb is on. The computer sleeping counts as time away.

Every reminder is stored with what came of it. It counts as followed when you do what it asked within 10 minutes at the PC (5 for drifting), and as ignored otherwise.

## How a Window Is Decided

1. Private windows are hidden and not counted.
2. Your own label for that page or window. A running `study` command comes before labels made earlier.
3. Your `studyKeywords`.
4. App rules: an editor is focus and a game is chill, whatever the title.
5. The model, which weighs the words of the title, your past labels, and any matching title rule. Below the confidence threshold it falls back to the rule, or leaves the time uncounted and asks you.

A label for a whole app, given in the Dashboard, comes right after your labels for single pages. Apps are also recognised from the categories in their `.desktop` file, and games from their launcher.

Try it from a terminal: `focusguard test-match brave-browser "Hash Tables Lecture 4 - YouTube"`.

## Standalone Dashboard Web App & Personal AI Model

Click **Dashboard** in the FocusGuard bar popup (or run `omarchy-shell focusguard dashboard`) to open the full desktop analytics view:

- **Today:** the day in one line, what the time went to, and every app and page. Press a label to correct it on the spot, with Undo.
- **Trends:** 7 or 30 days: focus and chill per day, your best focus hours, what pulls you out of focus, sessions, and reminders.
- **Teach:** one question at a time about windows FocusGuard is unsure of, words that always mean focus, and what it has learned.
- **Settings:** focus sessions, notifications, sounds, labels, limits, the chill bank, tracking and away detection, guessing (with the matching rules), and your data (export and delete). Changes save by themselves.

A label for a whole app is stricter than a guess: if you label a game Gaming, the Gaming Limit may close it.

## ActivityWatch JSON & CSV Export

Open the **Dashboard > Settings > Your data**, pick a range and a file type, and download:

- **ActivityWatch JSON (`aw-json`)** — writes an ActivityWatch-compatible bucket JSON file (`aw-watcher-window` event schema) so you can import your history into ActivityWatch or external analytics tools.
- **CSV (`csv`)** — writes a flat spreadsheet-ready CSV of tracked window intervals.

## License

MIT — see [LICENSE](LICENSE).

The voices in the sound profiles are synthetic, made with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) and, in *Military with voice*, [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS). Both models are Apache-2.0; neither is part of FocusGuard.
