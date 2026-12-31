# FocusGuard

FocusGuard watches which window you use and shows how much of your day went to focus and how much to chill. It reminds you to focus, to get up, and to stop, and it can close an app when its daily limit runs out.

<p align="center"><img src="preview.png" alt="The FocusGuard Dashboard, with a timeline of the day and the time per app, beside the popup on the Omarchy bar, with a focus session, a button for each label, and the Enforce limits switch" width="840"></p>

> [!IMPORTANT]
> **FocusGuard can close windows, but only after you allow it.** A new installation only reminds you. Turn on **Enforce limits** in the popup, and limits set to *Close the window* do so, after a warning and time to save.
>
> With it on, the *Gaming Limit* that comes with FocusGuard closes games after 15 minutes a day, plus 20 minutes for each hour of focus, up to 45. A browser window counts as a game while its title contains a word like "Steam" or "Minecraft", and then the whole window closes. Look at **Dashboard > Settings > Limits** first.

## Install

```bash
omarchy plugin add https://github.com/AbdulrahmanHR/omarchy-focusguard --enable
```

Everything it needs comes with Omarchy: `python`, `hyprland`, and `libpulse` (to notice a playing video). Sounds use `pw-play` from `pipewire-audio`, or `paplay` from `libpulse`. The Dashboard opens in a Chromium-based browser. There is nothing to download, no `pip`, and no root access.

## The first five minutes

1. **Click the new icon on the bar.** The popup shows your chill time left and the window in front.
2. **Decide about closing.** Limits only remind you until you turn on **Enforce limits**.
3. **Correct a guess.** The lit button is what FocusGuard thinks you are doing. Press another one if it is wrong; it learns from that.
4. **Open the Dashboard** from the popup. **Guide**, at the top, explains each part with your own settings. Then look at **Settings > Limits**. Change the Gaming Limit, or add one for an app of your own.
5. **Press Start** under *Focus session*. After 50 minutes of focus you are told to take a break.

The switch at the top of the popup turns everything off, tracking too. Right-click the bar icon to show or hide the minutes.

<p align="center"><img src="docs/dashboard.png" alt="The FocusGuard Dashboard: a timeline of the day, where the time went, and every app with its label" width="840"></p>

## Privacy

**Nothing leaves your computer.** There is no account, no telemetry, and no update check.

What is stored (your history and exports are readable only by your user):

| Where | What |
| --- | --- |
| `~/.local/share/focusguard/activity.db` | For each window you used: app, **window title**, start and end, and label. Also the labels you gave, your focus sessions, and the reminders. Kept until you delete it. |
| `~/.config/focusguard/config.json` | Your settings, limits, and matching rules. |
| `~/.local/share/focusguard/exports/` | Exports you make on the command line. |

- Window titles can say a lot: page names, file names, chat partners. To delete them, use **Dashboard > Settings > Your data**.
- Private browser windows are stored as "Private Window", without their title. They are recognised by the words browsers put in the title, so a browser that adds none is not recognised.
- To tell a video or a call from an empty chair, FocusGuard asks which apps play or record sound. It never records, and never uses the camera. To recognise games, it looks at how the window's program was started.
- The Dashboard is a small web server on `127.0.0.1:47621`. It runs only while the Dashboard is open, stops within a minute after, and answers only programs of your own user, not other websites or other users.

## Limits

Set them in **Dashboard > Settings > Limits**, for a label, an app, a category, or words in the title. A limit allows some time per day, or nothing at all (a block), always or only at certain hours. For each one you choose what happens then: **Remind me** or **Close the window**.

What comes with a new installation. The two that close windows only remind until **Enforce limits** is on:

| Limit | On | What it does |
| --- | --- | --- |
| Gaming Limit | yes | **Closes** games when your chill time runs out: 15 minutes a day plus what you earn, at most 45 |
| Video Reminder | yes | Reminds you after 30 minutes of video |
| Social Media Limit | yes | Reminds you after 20 minutes |
| Study Hours Gaming Block | no | Would **close** games on weekdays from 9:00 to 17:00 |

Before a window is closed:

- You are warned first. If a limit has not warned you about the time you have now, it says so and leaves five minutes to save. A block does the same for a window that was already open, but closes a new one at once.
- The window is asked to close, as if you closed it yourself, so an app can still ask to save your work.
- What the model only guessed never closes a window. That takes a label you gave or a matching rule, and some rules come with FocusGuard, such as the one for games.
- If there is a mistake in `config.json`, limits only remind until it is corrected.

## Focus sessions and reminders

The countdown runs while you focus and pauses while you chill or are away. Then FocusGuard times the break and calls you back.

Outside a session it speaks up after 30 minutes at the computer without focus, and after 60 minutes without a pause. In a session it reminds you when you drift to chill for 2 minutes. Reminders wait while something is fullscreen or Do Not Disturb is on. Change the times, or turn any of them off, in **Dashboard > Settings > Notifications**.

There are five sets of sounds: *Gentle*, *Airplane*, *Military*, *Military with voice*, and *Nature documentary*. For your own, put files named `break`, `resume`, `nudge`, `stand`, `drift`, `warn`, and `limit` (`.wav`, `.ogg`, or `.flac`) in `~/.config/focusguard/sounds/<name>/`.

## Update

```bash
omarchy plugin update io.github.abdulrahmanhr.focusguard
omarchy restart shell
```

The restart matters: until then the old version keeps running.

## Remove

```bash
omarchy plugin remove io.github.abdulrahmanhr.focusguard
```

Your history and settings stay, in case you come back. To delete them too:

```bash
rm -r ~/.config/focusguard ~/.local/share/focusguard
```

## Reference

### Labels

There are ten to start with: Coding, Writing, Studying, Working (Focus); Gaming, Watching, Browsing (Chill); Messaging, Worship, Errands (not counted). Add, rename, or remove them in **Dashboard > Settings > Labels**, up to six in each group.

Removing a label deletes nothing: you choose which label its time counts as, and putting it back brings its time back. A label that a limit or a matching rule uses cannot be removed until you change that.

### How a window is decided

1. Private windows are hidden and not counted.
2. Your own label for that page or window, then your label for the whole app.
3. Your `studyKeywords`: a title that contains one is focus.
4. App rules: an editor is focus and a game is chill, whatever the title. With guessing off, the matching rule with the highest `priority` decides instead, for the app or the title; one marked as only a hint counts only if no other fits.
5. The model. It starts with basic words in English, Arabic, and Turkish, and learns from your labels. When it is not sure, a title rule decides, or the time is not counted and FocusGuard asks you.

Windows you look at for less than 3 seconds are not counted.

### Shell commands

For key bindings and scripts:

```bash
omarchy-shell focusguard status                 # Everything as JSON
omarchy-shell focusguard dashboard
omarchy-shell focusguard mode remind            # Or enforce
omarchy-shell focusguard power toggle           # Or on, off
omarchy-shell focusguard session start          # Or stop, skip, extend, dismiss
omarchy-shell focusguard override studying      # Label the window in front; auto takes it back
omarchy-shell focusguard study brave-browser 60 # Count a whole app as focus for 60 minutes
```

### Command line

The `focusguard` command is in the plugin folder. To use it from anywhere:

```bash
ln -s ~/.config/omarchy/plugins/io.github.abdulrahmanhr.focusguard/bin/focusguard ~/.local/bin/focusguard
```

Delete that link when you remove the plugin.

```bash
focusguard stats --range week
focusguard export --format csv --range all      # Or aw-json, the format of ActivityWatch
focusguard labels                               # Also: add, rename, remove, restore
focusguard rules list
focusguard test-match brave-browser "Hash Tables Lecture 4 - YouTube"
focusguard clear --today                        # Or --history, --model, --all
```

### Settings in the file

Everything is in the Dashboard, but you can also edit `~/.config/focusguard/config.json`; changes apply at once. Some of it:

| Key | Default | Meaning |
| --- | --- | --- |
| `enforcementMode` | `"remind"` | `"enforce"` lets limits close windows |
| `barIcon` | `"peak"` | FocusGuard's icon: `"peak"` or `"badge"` |
| `warningsMinutes` | `[5, 1]` | Warnings before a limit runs out, up to ten. `[]` leaves only the notice at the end |
| `limitRepeatMinutes` | `10` | How often a used-up limit reminds again; `0` is once a day |
| `playBank` | on | Chill time per day (`dailyBasePlayMinutes`), earned per hour of focus (`earnMinutesPerWorkHour`), and at most (`dailyMaxPlayMinutes`) |
| `afkTimeoutSeconds` | `180` | How long without input before FocusGuard checks whether you are there |
| `presence.maxWatchMinutes` | `120` | After this long without input you are away, even if a video plays; `0` is no maximum |
| `minDwellSeconds` | `3` | Shorter looks at a window are ignored |
| `studyKeywords` | `[]` | Words that make a title count as focus, such as `"calculus"` |
| `privacy.redactPrivateWindows` | `true` | Hide the titles of private browser windows |

The file may be a symlink, for example into your dotfiles.

### Battery

FocusGuard sleeps until something happens: another window, a limit that is due, or once a minute while time is counting. The popup has no timers.

## License

MIT, see [LICENSE](LICENSE). To work on the code, start with [AGENTS.md](AGENTS.md).

The voices in the sounds are synthetic, made with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) and, in *Military with voice*, [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS). Both models are Apache-2.0, and neither is part of FocusGuard.
