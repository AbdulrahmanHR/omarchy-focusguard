# Changelog

All notable changes to FocusGuard will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.8.7] - 2027-01-02

### Fixed
- Leaving a page for one whose title keeps changing, such as a chat that flashes "New message", now stops the time of the page you left. It went on counting, and a limit could close the browser for it. The same goes for going to another window with such a title, such as a terminal with a spinner.
- A limit no longer closes a browser that has just moved on to a page the limit is not about.

## [1.8.6] - 2027-01-02

### Security
- The Dashboard's server answers 16 connections at once at most, one request on each, and cuts a connection off after a minute (an export after ten). Besides one export, two requests at most work on the history at once, and reading stops when that time is up.
- Exports are always readable only by you, also when they replace a file that others could read.
- *Delete today* now also overwrites the deleted titles in the files of the database, where they used to stay for a while.
- Titles are kept to 1000 characters, and a title full of spaces no longer takes long to recognise.

### Fixed
- Saving a long history no longer needs memory for all of it: exports are written and sent piece by piece, one download at a time, and up to 512 MB. A larger one is refused. An earlier export with the same name stays if the new one fails.
- Looking at a month with very many different titles needs far less memory.
- Labelling a page on a day with very many titles no longer keeps the tracker from saving, which could restart it.

## [1.8.5] - 2026-12-31

### Changed
- The *Peak* icon is larger: it fills its space, like the other icons on the bar.

## [1.8.4] - 2026-12-31

### Added
- **A new icon:** a peak for focus, and the water below it for chill. Choose between two drawings, *Peak* and *Badge*, in **Dashboard > Settings > Icon**. The bar, the popup, and the Dashboard change at once.
- Pictures of the popup and the Dashboard in the README, made with invented data (`tools/make_screenshots.py`).

### Changed
- **Guide:** now a page of its own that explains each part, with examples from your own settings and links to the right place. It still opens only when you press it.
- **A new installation only reminds.** No window is closed until you turn on *Enforce limits*. Your own setting stays as it is.
- The plugin ID is now `io.github.abdulrahmanhr.focusguard`. Settings and history stay where they were.

### Security
- The Dashboard answers only programs of your own user, and a website can no longer slip a request past its checks.
- History, exports, and their folder can be read only by you.

### Fixed
- The bar icon and its number stay readable when the bar has no background and the wallpaper does not match the theme, such as a light theme on a dark picture (alerts keep the red of the theme).
- Limit notices now have an icon too, the same one as the other reminders.
- `omarchy-shell focusguard mode` with an unknown word no longer turns closing on.
- A chill bank setting in `config.json` that is not a number no longer stops FocusGuard.
- With a used-up limit set to remind once a day, giving it more time (more minutes, or a larger chill bank) and using that up too now reminds you again.
- If FocusGuard crashes right after saying that a limit is used up, it no longer says so twice.
- Dashboard: the bars under the apps on Today are as long as their share of time; the longest ones all looked equal.

## [1.8.3] - 2026-12-31

### Changed
- **Military with voice:** a new voice, a sergeant shouting short orders over a field radio.

## [1.8.2] - 2026-12-31

### Added
- An on/off switch in the top bar of the Dashboard, the same as the one in the popup.
- **Military with voice:** a second Military sound set, with spoken orders after the signals.

### Changed
- **Military** is now only signals: drum, bugle, and field radio, without speech.
- A limit with a mistake in it, such as minutes that are not a number, is not used, and the Dashboard says so.

### Fixed
- **A limit that closed a window could close the next one too,** whatever it was. Only the window the limit is about is closed now.
- **No window closes without a word.** A limit now always says so and leaves five minutes to save: also after a little time earned back, after chill time was spent on something else, after midnight, after an app or focus session ends, with `"warningsMinutes": []`, when another limit's reminder covers the same window, and when the only warning came seconds before the end.
- A limit you change to cover another app, and a block, leave five minutes for windows that were already open. Opening a blocked window still closes it at once.
- The five minutes come once. Renaming a limit or labelling something else no longer starts them again, and a limit switched off and on again within half an hour gives one minute.
- A "Save changes?" window that opens because a limit closed its app is left open for five minutes.
- Entries in `limits` or `categories` in `config.json` that are not objects are skipped, and stay in the file as you wrote them.
- A `config.json` that cannot be read no longer brings back limits that close windows: until it can be read, FocusGuard only reminds.
- Dashboard: the keyboard stays where it was after Undo, the top bar fits narrow windows, and the Guide is right about browser pages and about answers when guessing is off.

## [1.8.1] - 2026-12-30

### Added
- **Notifications:** a page in Settings to choose when each one comes: the two warnings before a limit runs out, how often a used-up limit reminds you again (or only once a day), and the reminders to do something useful, to get up, and to come back when you drift in a session. The last one can now be switched off too.

### Changed
- A used-up limit that only reminds repeats every 10 minutes instead of every 15.
- *Sessions and reminders* in Settings is now *Focus sessions*, with only the two lengths. The reminders moved to *Notifications*.

## [1.8.0] - 2026-12-30

### Added
- **Your own labels:** add a label to Focus, Chill, or Not counted, rename any label, and remove the ones you do not use, in the Dashboard or with `focusguard labels`. The popup shows the labels you have. FocusGuard learns your labels from your answers like the built-in ones. Without changes, the ten labels stay as they were.
- Removing a label deletes nothing. Its time counts as another label of your choice until you put it back, and then its past time and what was learned come back too. So do the apps you labelled with it. A label that a limit or a matching rule uses cannot be removed, and if a removal brings time into a limit that closes windows, you are warned first and get five minutes to save.

### Changed
- **Settings:** each section opens on its own page.
- A limit warns again after more than two minutes are earned back or given back, and always when a window it closed is opened again.

## [1.7.2] - 2026-12-30

### Fixed
- A limit that is close warns at 5 minutes and at 1 minute, not every minute in between. A minute earned back does not start the warnings over.
- A limit that only reminds repeats itself every 15 minutes, not every minute.

## [1.7.1] - 2026-12-30

### Added
- **Guide:** a button in the Dashboard that says in a few lines what to do on each page, and what to ignore. It never opens by itself.

### Changed
- Teach no longer shows a number to work through.

### Fixed
- Labelling something could still close a window with no warning, for example after an undo, or for a game that was only getting reminders. A label or setting that uses up a limit, or lets it close a window, now always gives five minutes to save.
- Earning a little Chill Bank time no longer buys another five minutes, and a limit written by hand without an id is enforced.

## [1.7.0] - 2026-12-30

### Added
- **Watching or away:** with no input, FocusGuard now tells watching a video or being in a call from being gone. It sees gamepads and the lock screen, and no longer counts the minutes before it noticed you had left. No camera, no microphone. Settings are in **Dashboard > Settings > Tracking**.
- **Ten activities instead of four:** Coding, Writing, Studying, Working (Focus); Gaming, Watching, Browsing (Chill); Messaging, Worship, Errands (not counted). Old history, labels, and rules carry over.
- **Two sound profiles:** *Military*, with drill orders, snare rolls, and field radio callouts, and *Nature documentary*, where a calm narrator observes the student.
- Label a whole app, or a page, right where you see it in the Dashboard, with Undo.

### Changed
- **New Dashboard:** Today, Trends, Teach, and Settings, in plain words. Settings save by themselves, and limits can be edited.
- **Tidier popup:** activities in rows by group, with arrow keys in both directions.
- Games and apps are recognised better, from their launcher and their `.desktop` file.

### Fixed
- A limit that runs out without a warning, for example after a label moved time into it, now says so and leaves five minutes before it closes anything.
- Today's limits are not used up by deciding older windows again after an update.
- A window opened just before you leave is no longer forgotten.

## [1.6.6] - 2026-12-30

### Changed
- Airplane: "Prepare to land." is now as fast as the "Low fuel!" calls before it.

## [1.6.5] - 2026-12-30

### Changed
- Airplane: "Low fuel! Low fuel!" is now said twice with no pause in between.

## [1.6.4] - 2026-12-30

### Added
- Each sound output keeps its own reminder volume. Speakers, headphones, and Bluetooth devices switch to theirs by themselves; the slider in **Dashboard > Limits & Controls** sets the one in use. An output you have not set yet uses the volume you had before.

## [1.6.3] - 2026-12-29

### Changed
- Airplane: "Check heading." now starts with a double beep.

## [1.6.2] - 2026-12-29

### Changed
- Airplane: "Pull up! Pull up!" is now a fast, clipped double call, as in a fighter jet.

## [1.6.1] - 2026-12-29

### Changed
- Airplane sounds: a limit that is close says "Low fuel! Low fuel! Prepare to land.", a reached one says "Pull up!" twice, and the call to do something useful is now a gate announcement.

## [1.6.0] - 2026-12-29

### Added
- **Activities:** the popup now has **Working, Studying, Playing, and Chilling**. The one it detects is lit, and it only says something when it is unsure. Press one to correct it, and press it again to take that back. Working and Studying count as Focus; Playing and Chilling count as Chill. The Dashboard shows the split, and limits can target a single activity.
- **Sound profiles:** *Gentle* (the sounds from 1.5.1) and *Airplane*, with cabin chimes, terminal announcements, and cockpit callouts. Add your own in `~/.config/focusguard/sounds/<name>/`.

### Changed
- Leisure is now called **Chill**. History, categories, and rules are renamed automatically.
- The first start decides unlabelled history again with the larger vocabulary, so some past time can move between Focus, Chill, and Neutral. Your own labels stay.
- On 110 titles it had never seen, a lit button was right 90% of the time, and it was unsure about a quarter of them.

## [1.5.1] - 2026-12-29

### Added
- A gentle sound with every reminder and limit warning, different for each, so you can tell them apart without looking. On/off, volume, and a button to hear each one are in **Dashboard > Limits & Controls**. Do Not Disturb keeps them quiet. `focusguard sound break` plays one from a terminal.
- A main switch at the top of the popup turns everything off: no tracking, limits, reminders, or sounds. It ends a running session and stays off after a restart. `omarchy-shell focusguard power off` does the same.

### Fixed
- Restarting or refreshing the bar no longer costs any session time: the seconds the restart takes are counted too. The reminder counters, open reminders, snoozes, and `study` timers now carry on as well.

## [1.5.0] - 2026-12-29

### Added
- **Focus sessions:** pick how long to focus and how long to rest, in the popup or with `omarchy-shell focusguard session start`. The countdown only runs while you are not on leisure and not away, and the bar shows what is left. During a session, pages the model is unsure about count as focus.
- **Reminders:** get up when a session is done, come back when the break is over, a note when you drift to leisure in a session, a nudge after 30 minutes at the PC without focus, and get up after 60 minutes at the PC without a pause. Most have buttons to act on them. Lengths and on/off are in the Dashboard.
- **What came of them:** the Dashboard shows sessions finished, breaks taken, and which reminders you followed or ignored.

### Changed
- Time the computer spends asleep is no longer stored as activity.
- The Dashboard follows your Omarchy theme again, and saving there no longer undoes changes made elsewhere since the page was opened.
- A limit rule has its own "At the Limit" choice (close the window or only notify), so changing its mode no longer loses it. "Group" rules now work.
- A `config.json` with a mistake in it is kept as `config.json.broken-<time>` instead of being replaced.
- The popup's one-hour Study session switch is replaced by focus sessions. `omarchy-shell focusguard study` still works.

## [1.4.0] - 2026-12-29

### Changed
- **The model now makes the decision.** Title rules are evidence it weighs instead of a verdict that overrides it. App rules (an editor, a game), study keywords, and your own labels still come first.
- New model: it starts with about 900 built-in focus, leisure, and neutral words in English, Arabic, and Turkish, so it works before you teach it anything, and it no longer treats the browser itself or the time of day as evidence. On 160 titles it had never seen it was right on 88% untaught (the previous one 56%), and on 89% after six one-sided labels (the previous one 46%).
- In a browser, **Focus** and **Leisure** now label the page in front instead of the whole window, and **Auto** undoes the label.
- A study session no longer teaches the model anything lasting.
- The Dashboard's review list puts the most uncertain time first, for every app, and shows why the model guessed what it did.

### Added
- The popup says how the window was decided ("AI: 93% sure, from ...") and asks when the model is not sure.
- One label also settles similar windows from the same day.
- A self-check: how many of your labels the model guesses when each is hidden from it.
- Limits never close a window on the model's word alone; without a rule or a label behind it, they only remind.

### Fixed
- With only a few labels, all from the same group, the old model counted nearly every browser page as that group. Unlabelled history is decided again once after updating.

## [1.3.0] - 2026-12-29

### Added
- Keyboard control in the bar popup: arrows or `hjkl` move, `Enter` / `Space` activates.

### Changed
- Productivity is now called **Focus** and Play is now called **Leisure**, in the popup, Dashboard, CLI, and categories. Saved history, categories, and limit rules are renamed automatically; `focus` and `leisure` work as override names, and the old names still do.
- A window has to stay in front for 3 seconds by default (was 4) before it counts.
- Rebuilt the bar popup from Omarchy's own controls. It leads with the leisure time left, uses only theme colors and corners, shows app names instead of window ids, and has one Dashboard button.
- Study session and Enforce limits are now labeled on/off switches that say what they do.

### Fixed
- Private windows in Brave and other Chromium browsers are now recognized. Their titles do not say "Incognito", so page titles were being stored. A window that opened on a new private tab stays hidden until it closes. A link opened directly in a new private window can still be missed until a new tab is opened in it.
- Switching to or from a window whose title keeps changing, such as a terminal with a spinner, is no longer missed.
- Minutes on the bar no longer freeze while you stay in one window; totals are re-sent once a minute while focus or leisure time is counting.
- Opening the popup now refreshes today's totals.
- Hiding the minutes with a right-click is saved and survives a shell restart.

## [1.2.0] - 2026-12-29

### Added
- **Toggleable Bar Minutes (`showMinutes`):** Right-click the bar icon to show or hide the remaining Play Bank minutes beside the icon (urgent `BLOCK` alerts still display). Exposed `showMinutes` in `manifest.json` (`barWidget.defaults` / `barWidget.schema`) so the default can also be configured in Omarchy bar settings.

### Changed
- **Focus Target Bar Icon:** Switched the FocusGuard icon from the shield glyph to the Material Design focus target glyph (`󰓾` / `md-target`).
- **Focused Quick-Control Bar Popup (`Panel.qml`):** Rebuilt the bar popup from scratch as a compact, zero-tab, zero-scroll Omarchy quick-control card (~340px wide) featuring the live header + Dashboard launcher, conditional alert/snooze banner, Today summary card (Productivity %, Play Bank remaining, animated Productivity vs Play bar), Now Focusing card (active app/category, window title, `Productivity | Play | Auto` override, 1h Study Session toggle), and slim footer (`Enforce | Remind` switch + `Rules & Analytics →` link).
- **Clear Popup vs. Dashboard Split:** Moved all charts, detailed activity history, limit rule editors, categories, and export/data controls exclusively to the standalone Dashboard web app, keeping the bar popup fast and glanceable.
- Trimmed `i18n/en.json` to match the streamlined popup strings.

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
