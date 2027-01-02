# FocusGuard Contributor & Agent Guide

Guidance for humans and coding agents working on `io.github.abdulrahmanhr.focusguard`.

## Architecture & File Map

- `manifest.json` — Omarchy plugin metadata (`service` + `bar-widget`, `keepLoaded: true`) and SemVer `version`.
- `default-config.json` — Default user configuration copied to `~/.config/focusguard/config.json` on first run.
- `Service.qml` — Always-loaded Quickshell service. Spawns `bin/focusguard-daemon.py`, bridges Wayland `IdleMonitor` (`respectInhibitors: false`: real input only) and `FileView` config hot-reload, and exposes `Commons.ShellIpc` target `focusguard` (`status`, `mode`, `override`, `study`, `dashboard`).
- `Panel.qml` — Bar widget and popup, built from `qs.Ui` controls with one cursor shared by keyboard and mouse. Reads shared state from `Service.qml` via `Shared.js` and asks for fresh totals when opened. Rules, charts, and settings belong in the Dashboard.
- `Mark.qml`, `assets/peak.svg`, `assets/badge.svg` — FocusGuard's own icon: a peak (focus) over water (chill), alone or cut out of a disc. The setting `barIcon` (`peak` or `badge`, anything else means `peak`: `bar_icon()`) picks one. The drawing is in three places, the files, `Mark.qml`, and `MARKS` in `web/app.js`; change all of them, as `TestIcon` compares them. Peak shows only its part of the 24 by 24 grid (the `viewBox` of its file), so it fills the space like Badge does with its disc. The files have a colour of their own that shows on light and dark, for a browser tab or a launcher (`Icon=`); everything else follows the theme. Cards cannot tint a file, so they use the glyph `CARD_GLYPH`.
- `Shared.js` — `.pragma library` singleton holding the active `Service.qml` instance and pure formatting/markup-neutralization helpers.
- `i18n/en.json` — Translation catalog consumed by `Commons.Translations` in `Panel.qml`.
- `bin/focusguard_core.py` — Pure stdlib core: config loading/saving, private-window ingress redaction (`redact_title_if_private`), priority regex `Classifier`, `PlayBank`, `LimitEvaluator`, and SQLite WAL `ActivityStore` (`~/.local/share/focusguard/activity.db`) with AW JSON/CSV export. Exports are written span by span (`_spans_between()`) and stop at `MAX_EXPORT_BYTES`: never collect a whole history in a list.
- `bin/focusguard_labels.py` — The built-in activities (`ACTIVITIES`, `ACTIVITY_LABELS`, `DEFAULT_ACTIVITY`) and `Labels`, the list one config gives. `labels()` is the list in use in this thread; `ensure_config()` renews it, so read the config before using labels. Changes go through `edit_labels()` in the core, for the Dashboard and the CLI alike.
- `bin/focusguard_ml.py` — `PersonalClassifier`: every title word votes with the log of how lopsided its history is; `judge()` returns group, confidence, and the words behind it; `activity()` then picks one of the activities in that group. Labels live in the `ml_examples` table. A browser class is never evidence.
- `bin/focusguard_apps.py` — What the system says an app is for, from `.desktop` categories and launcher marks on game processes. Results are kept in the `app_hints` table.
- `bin/focusguard_presence.py` — `watching()` and `Presence` decide active, watching, or away from plain data; `gather()` and `Gamepads` read the desktop, only while idle.
- `bin/focusguard_coach.py` — `Coach`: focus sessions, breaks, and reminders. Told what is going on through `observe()`, says when to wake through `next_wakeup()`, stores outcomes in `coach_sessions` / `coach_prompts` and every running timer in `coach_state`, so a restart loses nothing.
- `bin/focusguard_sound.py`, `sounds/`, `tools/` — Reminder sounds: the player (asks `pactl` for the current output only when a sound is due, to use its volume from `coach.soundVolumes`), one folder per profile, and the scripts that make them (`make_sounds.py` for *Gentle*; `make_airplane_sounds.py` for *Airplane*, which needs Kokoro and ffmpeg; `make_military_sounds.py` and `make_documentary_sounds.py` use its helpers; the first makes *Military* without speech, and with `--voice` *Military with voice*, from the raw takes in `tools/military-voice/`; `make_military_takes.py` makes new takes and needs Qwen3-TTS and a GPU). Change the scripts, not the files.
- `bin/focusguard_seed.py` — built-in starter words. Only general vocabulary that fits one group; measure changes on titles you did not write the words for. The Marketplace's scanner takes the names of privilege and service commands for the commands themselves, so they are left out.
- `bin/focusguard-daemon.py` — Long-lived headless tracker listening on Hyprland `socket2.sock` + `stdin` via `selectors.DefaultSelector()`, enforcing `minDwellSeconds` pass-over debounce, limits, notifications, and `hyprctl dispatch closewindow`.
- `bin/focusguard-dashboard.py` — On-demand local HTTP server (`127.0.0.1:47621`) and `omarchy-launch-webapp` launcher with 45s idle auto-shutdown and Omarchy `colors.toml` theme parsing.
- `bin/focusguard` — User CLI (`stats`, `export`, `labels`, `rules list`, `test-match`, `config-path`, `dashboard`, `ml stats|teach`, `clear`).
- Activities: users rename, remove, and add their own (`"activities"` in the config, only what differs from the built-in ten). Decide and store windows under the raw id, removed or not (a removed `playing` still means a game), and pass it through `shown_activity()` or `Labels.resolve()` where it is shown, counted, or matched by a limit. Never index `ACTIVITIES` with an id that may be a user's. A whole-app label is a category whose id starts with `app-label:`.
- `web/` (`index.html`, `styles.css`, `app.js`, `guide.js`) — Zero-dependency offline Dashboard UI using DOM/SVG builders. `guide.js` holds all words of the Guide, one entry per topic; `app.js` lends it the settings and shows it. When behaviour or a name on screen changes, change its sentence there too: the numbers follow the config by themselves, the sentences do not. It opens only when asked: no tour, no badge, nothing to complete.
- `tests/` — Unit and integration tests (`unittest`). `tests/desk.py` is a pretend desktop with a clock, windows, and a user, for anything about limits: nothing in it reaches the real one.

## Protocols & APIs

### Daemon ↔ `Service.qml` (stdin/stdout JSON lines)
- **Commands (`Service.qml` → daemon `stdin`):**
  - `ping`, `input` (`idle: bool`, `lastInput`: epoch seconds), `afk` (`afk: bool`, for older callers), `snapshot` (`range: "today"|"week"`)
  - `set_enforcement` (`mode: "enforce"|"remind"`)
  - `override` / `set_override` (`group: "work"|"play"|"neutral"|"auto"` — `"focus"` / `"productivity"` mean `"work"`, `"chill"` / `"leisure"` mean `"play"`, and an activity (its id, its name, or an alias such as `gaming`) means its group and is stored in `activity`; the UI says Focus and Chill, the code keeps `work` / `play`. Anything else is an `error` and changes nothing)
  - `app_override` (`app`, `group`, `minutes`)
  - `power` (`on: bool`, saved as `enabled`; off stops tracking, limits, reminders, and the Hyprland connection)
  - `session` (`action: "start"|"stop"|"skip"|"extend"|"dismiss"|"seen"`, with `:<session id>` to act only on that session, optional `focus` / `break` minutes, which are saved)
  - `snooze` (`ruleId`, `minutes`), `toggle_rule` (`ruleId`, optional `enabled`), `set_rule_mode` (`ruleId`, `mode`), `add_rule` (`rule` or `app`/`mode`/`dailyMinutes`), `delete_rule` (`ruleId`)
  - `export` (`format: "aw-json"|"csv"`, `range`, optional `out`), `reload`
- **Events (daemon `stdout` → `Service.qml`):**
  - `status` (`active`, `today`, `activities` (the visible labels in order: `id`, `group`, `label`, which is null for a built-in one under its own name), `enforcementMode`, `barIcon`, `afk`, `presence` (`active`, `watching`, `away`), `presenceReason`, `alert`, `afkTimeoutSeconds`, `configPath`)
  - `snapshot` (`range`, `summary`, `categories`, `topApps`, `topTitles`, `hourly`, `limits`, `configPath`)
  - `exported` (`format`, `path`)
  - `error` (`message`)

### Dashboard REST API (`bin/focusguard-dashboard.py`, `127.0.0.1` only)
- **GET:** `/api/health`, `/api/theme`, `/api/activities`, `/api/apps`, `/api/overview`, `/api/insights`, `/api/coach`, `/api/sounds`, `/api/config`, `/api/export` (plus strict static allowlist `/`, `/styles.css`, `/app.js`, `/guide.js`, and `/icon.svg`, the file in `assets/` that `barIcon` names).
- Only this user's own programs are answered (`verify_request()`), and only under a `Host` that names this server. A connection gets one request and one answer, `CONNECTION_SEC` in all, and one of `MAX_CONNECTIONS` threads; `service_actions()` cuts off the late ones. `/api/export` runs one at a time with `EXPORT_SEC`, from a nameless file beside the database. Besides the export, what reads or changes the history waits for one of `MAX_WORKING` turns (`_turn()`), and reads use `_store_to_read()`, which stops SQLite when the connection's time is up. The page loads nothing from elsewhere and cannot be framed (`PAGE_HEADERS`).
- **POST** (1 MiB body cap): `/api/heartbeat`, `/api/ml/teach`, `/api/ml/test`, `/api/ml/settings`, `/api/ml/reset`, `/api/data/clear`, `/api/sound`, `/api/config`. Requests with a foreign `Origin` are refused. `/api/config` takes `{"changes": {...}}` for settings and `{"edit": {...}}` for one rule, keyword, category, or label (`list: "activities"` with `op` `add`, `rename`, `remove`, or `restore`; see `edit_labels()`), and answers with the saved `config` and `skippedLimits`, the places in `config.limits` of those `good_limits()` leaves out (`GET /api/config?with=skipped` gives both too; neither is ever saved); anything that saves the config does so from a fresh copy inside `config_lock()`. `/api/ml/teach` also takes `scope: "app"` and `label: "auto"`; it returns an `undo` token, and sending that back restores exactly what the label changed.

## Hard Invariants

1. **Python 3 stdlib only:** Never add `pip` / third-party runtime dependencies in `bin/`.
2. **Offline, zero-CDN `web/`:** No external fonts, scripts, stylesheets, or network calls. Never use `innerHTML` or `window.confirm` in `web/`—construct DOM/SVG nodes via `createElement` / `createElementNS` and use inline 2-click confirmations.
3. **Zero idle CPU / no polling:**
   - `focusguard-daemon.py` must sleep in `selectors.DefaultSelector.select(timeout)` using dynamic next-wakeup deadlines (pending `minDwellSeconds` commit, limit warning/block, app override expiry, reconnect, or the 60s totals refresh while `work` / `play` time is counting or a session is on, the next coach deadline, the next presence look (only while idle or locked), and a store of what was counted every 60s, or 300s while away), never fixed tick polling.
   - `Panel.qml` must not introduce background `Timer` loops.
   - `focusguard-dashboard.py` runs only on demand and exits automatically after 45s without a `/api/heartbeat`.
4. **QML safety & Omarchy conventions (`Panel.qml`):**
   - Set `textFormat: Text.PlainText` on any `Text` displaying untrusted window/app titles or paths.
   - Use `Style.duration(...)` for animations so `Animations: Off` is respected.
   - Put all user-facing strings in `i18n/en.json` via `Commons.Translations`.
5. **Private files:** the config, the database, exports, and their folders are made for the user only (`0600` / `0700`), and `ActivityStore` closes a database that is open to others. Never open the database file besides SQLite: closing it drops the locks of the whole process.
   **Privacy at ingress:** Keep `redact_title_if_private()` enforced before window spans are stored, emitted, or passed to `PersonalClassifier.train_example()` when `privacy.redactPrivateWindows` is enabled.
6. **The model decides, but never closes a window alone:** `Classifier.decide()` is the only place that ranks label, keyword, app rule, model, and title rule. A category ending in ` > AI Learned` with source `ml` is limited to reminders. So is a limit on an activity the model guessed, or on a game only the system recognised.
7. **An update never spends today's limits:** time from before an update that changed how windows are decided stays as it was counted. Use `ActivityStore.rescore_from()`, not midnight, when deciding today's windows again.
8. **Removing a label never rewrites history, and never surprises:** a label that a limit or a category the user wrote names cannot be removed; an `app-label:` category keeps its raw id and resolves like history. A change that makes a label count as another (not a new name) makes closing limits warn again, over a restart too, and a block warns first about windows the change brought into it (`_warn_again_after_labels()`). A user label's id matches a limit only where the pattern spells it out.
9. **Notification settings only move notifications:** `warningsMinutes`, `limitRepeatMinutes`, and the reminders in `coach` never close a window or change the wait before one closes. The notice that a window is about to close has its own fixed times. Clean `warningsMinutes` where it is used (`clean_warnings()`), so what the user wrote in the file stays. The same goes for `limits` and `categories`: they may hold anything, so loop over `good_limits(config)` or `objects_in(...)` (`entries()` in `app.js`), change the list itself through `own_list()`, and never save a filtered copy.
10. **No limit closes a window the user was not told about:** every close goes through `_closes_in()`, the only place that lets one happen. *A notice counts for the windows its limit covered when it was given* (`heard`), today, until time is given back (`given_back`) or others use it up. If the limit was switched off and on or put back since, or did not cover such a window for a while, it still counts for half an hour, and one single minute to save comes with it (`AGAIN_SECONDS`, `again_at`). Otherwise the notice comes first and the window stays open for five minutes. What a window was promised is in `promised`, by limit. Never add another way around it.
    - *A window that was open before a limit covered it* gets the five minutes, also from a block, which otherwise closes a window as it is opened. Which was first is told by numbered looks: `began` for limits, `known_at` for windows. If nobody knows, the window gets them, once. Titles cannot tell, as a page goes on by itself behind another window, and are never saved.
    - *A wait stands still while nobody is there*, also over a restart (`_put_off_closing()`, `_go_on_waiting()`). If a restart cannot tell yet, it closes nothing until the shell says so, for a minute at most.
    - *A warning counts only if it leaves time to react* (`REACT_SECONDS`), and only while someone was there: a notice sent after the user left is sent again, and the five minutes stand still while they are away or the computer sleeps.
    - *The five minutes do not come back:* what is used meanwhile has to be earned back first, a wait that is on goes on whatever is changed, and labels or sessions back and forth leave `MOVED_SECONDS`.
    - *Of several limits on a window*, only the first to close it speaks (`_first_to_close()`).
    - *Close the window that was judged, or none:* never the one that has just come to the front, and give a "Save changes?" window that came of it, and "Save as" after that, the time to be answered (`_is_dialog()`): three times, until none came up for half an hour. A window that stays is asked again once a minute.
    - *A page that was left closes nothing:* if the title now in front is not covered, neither the close nor its first notice comes until it is clear what the window shows (`_is_on_it()`). A title that does not settle can count after three times `minDwellSeconds`, if the page was there before or all around it counts as the same (`_is_page_in_use()`). Then a limit may close the window only once it has been about every title for that long, with the user still in that window: they may be passing tabs. Counting and closing are two questions; never let the first answer the second. Hyprland sends `windowtitlev2`, `activewindow` (without an address), and `activewindowv2` for one new title, so the stay is joined again in `_join_stay()`; `Desk.turn()` does the same.
    - *Limits that are not the user's only remind:* a config that cannot be read gives the defaults with `enforcementMode` `remind`, and the daemon does not save them (`config_broken`).
    - After any change here, run `python3 tests/desk.py -v` (an evening of notifications: 8 with limits enforced, 11 when they only remind) and more seeds of `TestRandomDays` in `tests/test_limits.py`.
11. **Subprocess safety:** Pass argv lists (`shell=False` default) to `subprocess`—never shell interpolation.

## Versioning & Release Workflow

- Follow [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`), and do not rush: fixes and small additions are a `PATCH`; save `MINOR` for a large new part. Collect changes made on the same day into one release.
  1. Update `"version"` in `manifest.json`.
  2. Document changes under `[X.Y.Z] - YYYY-MM-DD` in `CHANGELOG.md`.
  3. Create an annotated git tag (`git tag -a vX.Y.Z -m "Release vX.Y.Z"`) on the release commit.

## Required Pre-Commit Checks

Run all applicable checks from the plugin root before committing:

```bash
python3 -m unittest discover -s tests -v
node --check web/app.js && node --check web/guide.js
omarchy plugin validate "$PWD"
omarchy agent look plugin "$PWD"
```

None of these load or show the popup. The plugin is `keepLoaded`, so the running bar keeps the old QML until the shell restarts. After any QML or `i18n/` change (only when `omarchy-hyprland-session-locked` fails: reloading plugins breaks a locked screen):

```bash
omarchy restart shell
omarchy-shell io.github.abdulrahmanhr.focusguard toggle   # open the popup, screenshot it, look at it
```
