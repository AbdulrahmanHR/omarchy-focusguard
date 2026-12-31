"use strict";

// The words of the Guide, one entry per topic, in the order of the list on its left.
//
// In a text, *stars* mark a name exactly as it is on the screen, and `ticks` a command or a file.
// Numbers and names come from the user's own settings, so the Guide never says something else than Settings.
// Every sentence has to be true of the code: check it there before changing one.
//
// `ui` is what app.js lends: how it builds nodes and writes numbers, and the settings. Nothing here reads the page.
function guideTopics(ui) {
  const { el, swatch, disclosure, duration, plural, cfg, groupInfo, inGroup, ruleSentence, closesWindows, limits, warnings, bankLeft } = ui;

  // ---------- Building ----------
  const rich = (parts) => parts.flat().map((part) => (typeof part !== "string" ? part : part.split(/(\*[^*]+\*|`[^`]+`)/).map((bit) => (
    /^\*.+\*$/.test(bit) ? el("strong", null, bit.slice(1, -1)) : /^`.+`$/.test(bit) ? el("code", null, bit.slice(1, -1)) : bit))));
  const p = (...parts) => el("p", null, rich(parts));
  const h = (text) => el("h3", null, text);
  const steps = (...items) => el("ol", null, items.filter(Boolean).map((item) => el("li", null, rich([item]))));
  const points = (...items) => el("ul", { class: "points" }, items.filter(Boolean).map((item) => el("li", null, rich([item]))));
  const terms = (...rows) => el("dl", null, rows.filter(Boolean).map(([name, ...text]) => el("div", null, el("dt", null, rich([name])), el("dd", null, rich(text)))));
  // A button to the place itself, and a link inside a sentence to another topic.
  const open = (name, target) => el("a", { class: "btn", href: "#" + target }, "Open " + name);
  const topic = (text, id) => el("a", { href: "#guide/" + id }, text);
  const places = (...links) => el("div", { class: "places" }, links);
  // Names the user wrote, which may run from right to left.
  const own = (name) => el("bdi", null, name);
  const list = (nodes) => nodes.flatMap((node, i) => (i === 0 ? [node] : [i === nodes.length - 1 ? " and " : ", ", node]));

  // ---------- The user's settings, in words ----------
  const time = (min) => {
    const hours = Math.floor(min / 60);
    const rest = min % 60;
    return [hours ? plural(hours, "hour") : "", rest || !hours ? plural(rest, "minute") : ""].filter(Boolean).join(" ");
  };
  const every = (min) => "every " + ({ 1: "minute", 60: "hour" }[min] || time(min));
  const seconds = (s) => [s >= 60 ? time(Math.floor(s / 60)) : "", s % 60 || s < 60 ? plural(s % 60, "second") : ""].filter(Boolean).join(" ");
  const short = (min) => duration(min * 60);
  const { playBank: bank, coach, presence, ml } = cfg;
  const banked = bank.enabled !== false;
  const earned = bank.mode !== "fixed";
  const guessing = ml.enabled !== false;
  const onlyRemind = cfg.enforcementMode === "remind";
  const away = seconds(cfg.afkTimeoutSeconds);
  const focus = groupInfo("work").label;
  const chill = groupInfo("play").label;
  const uncounted = groupInfo("neutral").label;
  const closing = limits.filter((rule) => closesWindows(rule, cfg));
  const named = (rules) => list(rules.map((rule) => own(rule.name || "a limit")));

  // ---------- Pictures ----------
  const group = (id, text) => {
    const labels = inGroup(id);
    return el("li", null, swatch(groupInfo(id).color), el("div", null, el("strong", null, groupInfo(id).label),
      labels.length ? el("span", { class: "quiet" }, labels.flatMap((a, i) => [i ? ", " : "", own(a.label)])) : null, el("p", null, text)));
  };

  // A made-up morning, with the name of each kind of mark under it.
  const ribbon = () => {
    const parts = [["up", 27, focus], ["down", 18, chill], ["flat", 27, uncounted], ["", 15, "Away"], ["up", 13, ""]];
    let at = 0;
    const marks = parts.map(([kind, width]) => {
      const mark = kind ? el("i", { class: "mark " + kind, style: { left: at + "%", width: width + "%" } }) : null;
      at += width;
      return mark;
    });
    return el("div", { class: "figure", role: "img", "aria-label": "An example of the ribbon: focus above the line, chill below it, not counted time as a thin mark on it, and a gap while away." },
      el("div", { class: "ribbon" }, el("i", { class: "base" }), marks),
      el("div", { class: "ribbon-names", style: { "grid-template-columns": parts.map(([, width]) => width + "fr").join(" ") } }, parts.map(([, , name]) => el("span", null, name))));
  };

  // The chill bank written like a sum on paper.
  const sum = (rows) => el("ul", { class: "figure sum" }, rows.filter(Boolean).map(([sign, min, text]) => el("li", { class: sign === "=" ? "total" : null },
    el("span", { class: "num" }, sign), el("span", { class: "num" }, short(min)), el("span", null, text))));
  const bankSum = () => {
    const spent = (most) => Math.min(30, most);
    const nothing = p("With these numbers a day has no chill time at all.");
    if (!earned) {
      const all = bank.fixedDailyPlayMinutes;
      if (!all) return nothing;
      return sum([["", all, "every day"], ["−", spent(all), "spent on chill"], ["=", all - spent(all), "left to spend"]]);
    }
    const start = bank.dailyBasePlayMinutes;
    const gain = bank.earnMinutesPerWorkHour * 2;
    const all = Math.min(bank.dailyMaxPlayMinutes, start + gain);
    if (!all) return nothing;
    return sum([
      start ? ["", start, "every day starts with this"] : null, gain ? [start ? "+" : "", gain, "earned by 2 hours of focus"] : null,
      all < start + gain ? ["=", all, "because a day never gives more"] : null,
      ["−", spent(all), "spent on chill"], ["=", all - spent(all), "left to spend"],
    ]);
  };

  const timeline = (closes) => {
    const ahead = warnings.map((min, i) => [time(min) + " left", closes && i === warnings.length - 1 ? "A warning. Save your work now." : "A warning."]);
    const repeat = cfg.limitRepeatMinutes;
    const end = !closes ? [["Used up", "A reminder. Nothing closes."], repeat ? [every(repeat).replace("e", "E") + " after that", "Another reminder, if you go on."] : null]
      : warnings.length ? [["Used up", "The window closes.", "end"]]
        : [["Used up", "The first notice. Save your work now."], ["5 minutes later", "The window closes.", "end"]];
    return el("ol", { class: "figure line" }, [...ahead, ...end].filter(Boolean).map(([when, what, last]) => el("li", { class: last || null }, el("strong", null, when), el("span", null, what))));
  };

  // ---------- The topics ----------
  return [
    {
      id: "start", name: "Start here", body: () => [
        p("FocusGuard sees which window is in front, and counts the time for you. There is nothing to fill in."),
        h("Every window is one of three things"),
        el("ul", { class: "figure kinds" },
          group("work", "Work, study, and what you want to get done." + (banked && earned ? " It earns chill time." : "")),
          group("play", banked ? "Fun and rest. It uses up chill time. That is what chill time is for." : "Fun and rest."),
          group("neutral", "It is saved, but it is neither focus nor chill.")),
        h("What to do first"),
        steps(
          ["Use the computer as usual for an hour. Then look at *Today*."],
          ["If a label there is wrong, press it and choose the right one. ", topic("How that works", "labels")],
          ["When you want to work, click the FocusGuard icon in the bar and press *Start*. ", topic("What happens then", "sessions")]),
        h("Can it close my windows?"),
        closing.length ? p("Yes. ", named(closing), " can do that now. You are told in time to save your work. If you do not want it, choose *Only remind me* in Limits.")
          : p("Not now. ", onlyRemind ? "*Only remind me* is on, so limits only send reminders." : "It only does that if you make a limit that says so."),
        places(open("Today", "today"), open("Limits", "settings/limits")),
      ],
    },
    {
      id: "today", name: "Reading Today", body: () => [
        p("The big number is your focus time. The line under it says how much chill you had", banked ? ", and how much is left to spend." : "."),
        h("The ribbon is your day"),
        ribbon(),
        p("Focus is above the line. Chill is below it. In a gap you were away, or the computer was off."),
        p("Point at any part to see which window it was. With the keyboard, use the left and right arrow keys."),
        h("The question at the top"),
        p("Today asks *What was it?* when something took 5 minutes or more and FocusGuard does not know it. Press one answer. The one that says *my guess* is what FocusGuard thinks. *Not now* hides the question."),
        h("When you are away"),
        p("After " + away + " without keyboard or mouse, FocusGuard checks if you are still there. If not, the time since your last touch is not counted. A locked screen is always away."),
        presence.detectWatching ? p("A film or a call still counts, " + (presence.maxWatchMinutes ? "for up to " + time(presence.maxWatchMinutes) + " without touching anything" : "however long it is") + ". The video has to play on the screen. Music alone does not count.")
          : p("*Notice when I am watching* is off, so a film counts as away if you touch nothing."),
        h("Windows you only pass"),
        cfg.minDwellSeconds > 0 ? p("A window that you leave in less than " + plural(cfg.minDwellSeconds, "second") + " is not saved. That time goes to the window before it. So passing a game on the way to your work adds no chill.")
          : p("Every window is saved, however short the visit. You can change that with *Ignore windows I only pass*."),
        h("If the day looks wrong"),
        p("Most often one label is wrong. ", topic("Correct it", "labels"), " and the numbers follow. If the time away is wrong, change it in Tracking."),
        places(open("Today", "today"), open("Tracking", "settings/tracking")),
      ],
    },
    {
      id: "trends", name: "Using Trends", body: () => [
        p("Trends shows when you focus well, and what stops you."),
        h("Day by day"),
        p("One bar is one day. Press it to open that day in Today. You can still correct its labels there."),
        h("Your focus hours"),
        p("The highest bar is the hour with the most focus. Try to keep that hour free for your hardest work."),
        h("What pulls you out of focus"),
        p("These are the pages you went to straight from focus. For example, “9 times” next to a page means that you left focus for it 9 times."),
        p("If the same page is always first, make a limit for it. Under *Limit*, choose *Words in the title* and type its name. ", topic("How limits work", "limits")),
        h("Longest stretch"),
        p("This is your longest focus without chill and without going away. Something that is not counted, such as a quick message, does not end it if it takes less than 2 minutes."),
        places(open("Trends", "trends"), open("Limits", "settings/limits")),
      ],
    },
    {
      id: "labels", name: "Correcting a label", body: () => [
        p("Press the label with the small arrow and choose the right one. FocusGuard corrects past time too" + (guessing ? ", and remembers your answer." : ".")),
        h("A whole app"),
        p("In Today, look under *Apps* and press the label next to the app. It holds for every window of that app, in the past and from now on."),
        h("One page in a browser"),
        p("A browser shows many different pages, so it has no label of its own. Press *Label pages*, then label each page."),
        h("One window of an app"),
        p("Press the name of the app to see its windows, and label only one. That label is stronger than the label of the app. For example, a video player can be chill, while one lecture in it is focus."),
        guessing ? null : p("Guessing is off now, so a label for one page or window only corrects the past. A label for a whole app works as always."),
        h("What changes"),
        points(
          "The app or page itself, on all past days. Pages that you labelled one by one keep their label.",
          guessing ? "After a label for one page: pages with a similar title, from today on. Their older days stay as they are." : null,
          banked ? "Your chill time and your limits for today. They use the same numbers." : "Your limits for today. They use the same numbers."),
        h("If you pressed the wrong one"),
        p("Press *Undo* in the message at the bottom. Is the message gone? Press the label again and choose *Let FocusGuard decide*."),
        h("From the bar"),
        p("Click the FocusGuard icon in the bar. The lit button is what the window in front counts as. Press another one to correct it.", guessing ? " This corrects today. The Dashboard also corrects older days." : " It holds for this window until you close it."),
        h("Your own labels"),
        p("You can add a label, such as Thesis, and give it its own limit. Press *Add a label* under " + focus + ", " + chill + ", or " + uncounted + "."),
        p("You can also rename and remove labels. No time is lost: you choose which label it counts as, and *Put back* brings the old one back."),
        places(open("Today", "today"), open("Labels", "settings/labels")),
      ],
    },
    {
      id: "guesses", name: "How it guesses", body: () => [
        p("FocusGuard reads two things: the name of the app and the title of the window. It does not see what is inside the window."),
        h("What decides"),
        p("The first one that fits decides:"),
        steps(
          guessing ? "Your label for this page or window." : null,
          "Your label for the whole app.",
          "Your focus words from Teach.",
          guessing ? "The app, if it has only one use. A code editor is focus and a game is chill." : null,
          guessing ? "A guess from the words in the title, if it is at least " + Math.round(ml.confidenceThreshold * 100) + "% sure." : null,
          guessing ? "A matching rule for the title. You find these rules in Guessing."
            : "A matching rule for the app or the title. You find these rules in Guessing. If several fit, the one with the highest *priority* decides. A rule that is only a hint counts only if no other fits. Guessing is off, so nothing is guessed."),
        p("If nothing fits, the time is not counted, and FocusGuard asks you."),
        h("An example"),
        p("You watch “Linear algebra, lecture 4 - YouTube”. YouTube is usually chill. But “linear”, “algebra”, and “lecture” are study words, so it counts as focus."),
        h("When it asks"),
        p("Teach shows windows from the last 7 days that took a minute or more and are not clear. Answer some, or none. *Skip* is fine."),
        guessing ? p("One answer labels that page, also in the past. FocusGuard also learns the words in its title, so it guesses similar pages better.")
          : p("Guessing is off, so an answer for one page only corrects the past."),
        h("If it is often wrong"),
        points(
          "Is it always the same app? Label the whole app.",
          "Does one word always mean focus for you, such as a course name? Add it in Teach, under *Words that always mean focus*. Choose a rare word, because short ones are found inside others: “art” is also in “smart”.",
          guessing ? "Does it guess wrong? Raise *How sure a guess must be*. Does it ask too much? Lower it." : null,
          "Do you want to know why? Type the title in Teach, under *Try a title*. Nothing is saved."),
        guessing ? h("A guess alone never closes a window") : null,
        guessing ? p("If only a guess says that a window belongs to a label, a limit on that label just reminds you. To let the limit close it, label the window or the app yourself.") : null,
        p("All of this runs on this computer, without the internet."),
        places(open("Teach", "teach"), open("Guessing", "settings/guessing")),
      ],
    },
    {
      id: "bank", name: "Chill bank", body: () => [
        ...(!banked ? [
          p("The chill bank is off. Chill time is still counted, but there is no amount to spend."),
          p("If you turn it on, " + (earned ? "focus earns chill time, and you see how much is left." : "you get " + time(bank.fixedDailyPlayMinutes) + " of chill every day, and you see how much is left.") + " With your numbers, a day would look like this:"),
        ] : [
          p(earned ? "Focus earns chill time. Chill uses it up. The chill bank is what you have left today." : "You get the same chill time every day. The chill bank is what you have left today."),
          h("An example with your settings"),
        ]),
        bankSum(),
        earned && bank.earnMinutesPerWorkHour > 0 && 60 % bank.earnMinutesPerWorkHour === 0
          ? p("That is 1 minute of chill for " + every(60 / bank.earnMinutesPerWorkHour) + " of focus. A day never gives more than " + time(bank.dailyMaxPlayMinutes) + ".")
          : earned ? p("A day never gives more than " + time(bank.dailyMaxPlayMinutes) + ".") : null,
        p("It starts again at midnight. What is left is not kept."),
        banked && bankLeft !== null ? p("Right now you have ", el("strong", null, duration(bankLeft)), " left.") : null,
        banked ? h("When it is empty") : null,
        banked ? p("The popup says *No chill time left*. Nothing closes because of that alone. Only limits with *End sooner if the chill bank is empty* follow it.") : null,
        ...(banked ? [followers()] : []),
        h(banked ? "If it does not fit you" : "To use it"),
        banked ? points(
          earned ? "Too strict? Raise *Every day starts with*." : "Too strict? Raise *Chill time every day*.",
          earned ? "You do not want to earn it? Choose *Same every day*." : "You want to earn it? Choose *Earned by focusing*.",
          "You do not want it at all? Turn off *Use a chill bank*. Your time is still counted.")
          : p("Turn on *Use a chill bank*."),
        places(open("Chill bank", "settings/bank")),
      ],
    },
    {
      id: "limits", name: "Limits", body: () => [
        p("Use a limit for the one thing that takes more time than you want. It can remind you, or close the window."),
        h("Your limits now"),
        limits.length ? el("ul", { class: "points" }, limits.map((rule) => el("li", null, el("strong", null, own(rule.name || "Limit")), ": ", ruleSentence(rule, cfg)))) : p("No limit is on."),
        onlyRemind ? p("*Only remind me* is on, so no window is closed.") : null,
        h("What happens when the time runs out"),
        ...(onlyRemind || (limits.length && !closing.length) ? [
          timeline(false),
          p("A limit with *Close the window* gives the same warnings. Then it closes the window", onlyRemind ? ", but not while *Only remind me* is on." : "."),
        ] : [
          timeline(true),
          p("If you open it again while the limit is used up, it closes again."),
          warnings.length ? p("If you could not be warned before, the window stays open for 5 minutes, so you can save your work. For example, when you add a limit for something you already used too long.") : null,
          p("A limit with *Remind me* never closes anything. " + (cfg.limitRepeatMinutes ? "It reminds you again " + every(cfg.limitRepeatMinutes) + " if you go on." : "It reminds you once a day.")),
        ]),
        h("If you need more time"),
        p("Click the FocusGuard icon in the bar and press *Snooze 5m*. The window stays open for 5 minutes from that moment. If the limit is used up by then, it closes without another warning, so save your work."),
        p("To stop all closing, turn off *Enforce limits* in the same popup. That is the same as *Only remind me* in Settings."),
        h("A good first limit"),
        steps(
          "Open Limits and press *Add a limit*.",
          ["Under *Which one*, choose what takes too much of your time", inGroup("play").length ? [", such as ", own(inGroup("play").at(-1).label)] : "", "."],
          "Under *Allow*, set 30 minutes a day.",
          "Under *Then*, leave *Remind me*. Press *Save limit*."),
        p("Try it for a week. If you ignore the reminders, change it to *Close the window*. But stay with *Remind me* for websites, because a browser closes with all its tabs."),
        disclosure("More about limits", points(
          "*Not allowed* means no time at all. With *Only on some days or hours* you can keep games away from 9:00 to 17:00. A game that was already open gets 5 minutes. One that you open later closes at once.",
          "The window closes as if you pressed its close button, so the app can still ask you to save.",
          "Do Not Disturb hides the warnings, but the limit goes on. " + (coach.soundEnabled === false ? "In fullscreen you do not see them either." : "In fullscreen you do not see them either. You only hear the sound."))),
        places(open("Limits", "settings/limits"), open("Notifications", "settings/notifications")),
      ],
    },
    {
      id: "sessions", name: "Sessions and reminders", body: () => [
        p("A focus session is a countdown that stops when you stop. " + time(coach.focusMinutes) + " means " + time(coach.focusMinutes) + " of work, even if you need longer for it."),
        h("Start one"),
        steps("Click the FocusGuard icon in the bar.", "Choose how long you want to focus and rest.", "Press *Start*. The bar shows the time that is left."),
        h("What pauses it"),
        p("Chill pauses it, and so does going away. Something that is not counted, such as a message, does not. If FocusGuard is not sure about a window, it counts as focus during a session."),
        p("A session does not block anything. To keep something closed, make a limit. ", topic("How limits work", "limits")),
        h("At the end"),
        p("You are told to rest, and a break of " + time(coach.breakMinutes) + " starts by itself. If you are not done, press *5 more minutes*. After the break, the next session starts only if you press *Start*."),
        h("The reminders"),
        terms(
          reminder("Remind me when I drift in a session", coach.driftEnabled, "After " + time(coach.driftMinutes) + " of chill in a session, but at most once " + every(coach.driftAgainMinutes) + "."),
          reminder("Remind me to do something useful", coach.nudgeEnabled, "After " + time(coach.nudgeMinutes) + " at the computer without focus, when no session is on."),
          reminder("Remind me to get up", coach.standEnabled, "After " + time(coach.standMinutes) + " without a pause, when no session is on. A pause is when you are away.")),
        p("They wait while Do Not Disturb is on or something is in fullscreen. You can change them or turn them off in Notifications."),
        h("The sounds"),
        coach.soundEnabled === false ? p("Sounds are off. To hear the reminders, turn on *Play a sound with each reminder*.")
          : p("Each reminder has its own sound. In Sounds, press every button under *Hear a sound* once. Then you know what a sound means without looking. Do Not Disturb keeps them quiet."),
        places(open("Focus sessions", "settings/sessions"), open("Notifications", "settings/notifications"), open("Sounds", "settings/sounds")),
      ],
    },
    {
      id: "bar", name: "The bar icon", body: () => [
        p("The FocusGuard icon in the bar is enough for most days. You need the Dashboard only to look back or to change something."),
        p("The peak is your focus, and the water below it is your chill. You can choose between two drawings of it in Settings, under Icon."),
        h("The number next to it"),
        terms(
          ["Most of the time", banked ? "How much chill time you have left today." : "How much of your focus and chill time was focus, in percent."],
          ["In a session or a break", "How long it still takes."],
          ["When a limit runs out soon", "How long you still have. The icon changes its color."],
          ["*BLOCK*", "A limit is used up, or this window is not allowed now."]),
        h("Click it"),
        p("You can correct the window in front, start a session, turn *Enforce limits* on or off, and open the Dashboard."),
        p("With the keyboard: arrow keys to move, Enter to press, Esc to close."),
        h("Right-click it"),
        p("This hides the number, or shows it again."),
        h("Turn everything off"),
        p("Use the switch at the top of the popup, or the one at the top right of this page. While it is off, nothing is counted, no reminder comes, and no limit works. A running session ends."),
        disclosure("Commands for a terminal or a key in Hyprland", el("dl", null, [
          ["omarchy-shell io.github.abdulrahmanhr.focusguard toggle", "Open or close the popup."],
          ["omarchy-shell focusguard dashboard", "Open the Dashboard."],
          ["omarchy-shell focusguard session start", "Start a focus session. To end it, use `session stop`."],
          ['omarchy-shell focusguard study "" 60', "Count the app in front as focus for 60 minutes, whatever it shows. Put this one on a key: in a terminal, the app in front is the terminal."],
          ["omarchy-shell focusguard power toggle", "Turn FocusGuard off, or on again."],
        ].map(([command, text]) => el("div", null, el("dt", null, el("code", null, command)), el("dd", null, rich([text])))))),
        places(open("Icon", "settings/icon")),
      ],
    },
    {
      id: "data", name: "Your data", body: () => [
        p("Everything stays on this computer. FocusGuard sends nothing over the internet."),
        h("What is saved"),
        points("For each window: the app, the title, when it was in front, and what it counted as.", "Your sessions, your reminders, and your answers."),
        p("A title can say a lot, such as the name of a page or a file. Your history stays until you delete it."),
        h("What is not saved"),
        points("What you type, and what is inside a window.", "Pictures or sound. FocusGuard does not use the camera or the microphone. To notice a call, it only checks if an app uses the microphone."),
        h("Private browser windows"),
        cfg.privacy.redactPrivateWindows !== false
          ? p("They are saved as “Private Window”, without the title, and they are not counted. FocusGuard knows them by their title. If a private window never says that it is private, it is saved like any other.")
          : p("*Hide titles of private windows* is off. Their titles are saved like all others."),
        h("If you do not want to be recorded"),
        p("Turn FocusGuard off with the switch at the top right, and on again later."),
        h("Copy or delete it"),
        p("In Your data, *Download* gives you a file for a spreadsheet or for ActivityWatch. Below it you can delete today, all history, your answers, or everything. There is no Undo for that."),
        h("Where it is"),
        points("`~/.local/share/focusguard/activity.db` has your history and your answers.", "`~/.config/focusguard/config.json` has your settings, limits, and labels."),
        places(open("Your data", "settings/data"), open("Tracking", "settings/tracking")),
      ],
    },
  ];

  function followers() {
    const using = limits.filter((rule) => rule.usePlayBank && rule.mode !== "block");
    if (!using.length) return p("None of your limits does that now.");
    const closes = using.some((rule) => closesWindows(rule, cfg));
    return p(using.length === 1 ? "Now that is " : "Now those are ", named(using), closes ? ". So an empty bank can close a window." : ". You only get a reminder.");
  }

  function reminder(name, on, text) {
    return ["*" + name + "*", on === false ? "Off." : text];
  }
}
