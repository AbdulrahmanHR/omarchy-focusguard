"use strict";

(() => {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const VIEWS = ["today", "trends", "teach", "settings", "guide"];

  const state = {
    view: "",
    date: "",
    onToday: true,
    days: 7,
    groups: [],
    activities: [],
    removed: [],
    labelRules: {},
    section: "",
    topic: "",
    guideFrom: { address: "today", scroll: 0 }, // Where the way back from the Guide leads.
    config: null,
    skippedLimits: [], // Places in the list of limits, of the ones the server does not use.
    sounds: null,
    apps: [],
    day: null,
    trends: null,
    coach: null,
    insights: null,
    review: null,
    failed: {},
    dismissed: new Set(),
    skipped: new Set(),
    lists: {},
    loadedAt: 0,
  };

  // ---------- Building nodes (no innerHTML anywhere) ----------
  const $ = (id) => document.getElementById(id);

  function append(node, children) {
    for (const child of [children].flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.appendChild(typeof child === "object" ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "data") Object.assign(node.dataset, value);
      else if (key === "style") for (const [prop, v] of Object.entries(value)) node.style.setProperty(prop, v);
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    return append(node, children);
  }

  function clear(node, ...children) {
    node.replaceChildren();
    return append(node, children);
  }

  const ICONS = {
    chevron: ["M9 6l6 6-6 6"],
    down: ["M6 9l6 6 6-6"],
    left: ["M15 6l-6 6 6 6"],
    check: ["M5 12.5l4.5 4.5L19 7.5"],
    close: ["M7 7l10 10", "M17 7L7 17"],
    play: ["M8 5.5v13l10.5-6.5z"],
    pencil: ["M4 20h4L19 9l-4-4L4 16z", "M13.5 6.5l4 4"],
    minus: ["M6 12h12"],
    plus: ["M6 12h12", "M12 6v12"],
    undo: ["M9 14L4 9l5-5", "M4 9h10a6 6 0 0 1 0 12h-3"],
  };

  function icon(name, size = 16) {
    const svg = document.createElementNS(SVG_NS, "svg");
    for (const [key, value] of Object.entries({
      viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor", "stroke-width": 2,
      "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", class: "icon-" + name,
    })) svg.setAttribute(key, value);
    for (const d of ICONS[name]) {
      const path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    }
    return svg;
  }

  // FocusGuard's own icon: the same drawings as assets/*.svg and Mark.qml. The first one is the usual one.
  const PEAK = "M3.628 14.554A0.506 0.506 0 0 1 3.224 13.743L10.859 3.624A1.426 1.426 0 0 1 13.141 3.624L20.776 13.743A0.506 0.506 0 0 1 20.372 14.554z";
  const WATER = "M6.204 16.532H17.796A0.828 0.828 0 0 1 17.796 18.188H6.204A0.828 0.828 0 0 1 6.204 16.532zM9.332 19.476H14.668A0.828 0.828 0 0 1 14.668 21.132H9.332A0.828 0.828 0 0 1 9.332 19.476z";
  const DISC = "M12 0A12 12 0 0 1 12 24A12 12 0 0 1 12 0z";
  const MARKS = { peak: [{ d: PEAK }, { d: WATER, opacity: 0.6 }], badge: [{ d: DISC + PEAK + WATER }] };

  // The part of the drawing that is shown: Peak has no disc around it, so it fills the space by itself.
  const MARK_VIEWS = { peak: "2.9 3 18.2 18.2", badge: "0 0 24 24" };

  function mark(name, size) {
    const make = (tag, attrs) => {
      const node = document.createElementNS(SVG_NS, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    };
    const svg = make("svg", { viewBox: MARK_VIEWS[name], width: size, height: size, fill: "currentColor", "fill-rule": "evenodd", "aria-hidden": "true" });
    return append(svg, MARKS[name].map((part) => make("path", part)));
  }

  const markIn = (cfg) => (Object.keys(MARKS).includes(cfg.barIcon) ? cfg.barIcon : Object.keys(MARKS)[0]);

  const swatch = (color) => el("i", { class: "swatch", style: { background: color } });

  // ---------- Words and numbers ----------
  function duration(seconds) {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 60) return s > 0 ? "<1m" : "0m";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return h > 0 ? h + "h" + (m > 0 ? " " + m + "m" : "") : m + "m";
  }

  const minutes = (n) => duration(n * 60);
  const percent = (part, whole) => (whole > 0 ? Math.round((part / whole) * 100) : 0);
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");
  // A name inside a sentence, so one in Arabic does not reorder the words and numbers after it.
  const inline = (name) => "\u2068" + name + "\u2069";
  // The limits or categories that are objects. The config file may hold anything else in between, which stays there.
  const entries = (cfg, key) => (Array.isArray(cfg?.[key]) ? cfg[key].filter((e) => e && typeof e === "object" && !Array.isArray(e)) : []);
  const daysOf = (schedule) => (Array.isArray(schedule?.days) ? schedule.days : [1, 2, 3, 4, 5, 6, 7]).map(Number).filter((d) => d >= 1 && d <= 7);

  function clock(ts) {
    const d = new Date(ts * 1000);
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }

  function localDate(iso) {
    const [y, m, d] = String(iso).split("-").map(Number);
    return new Date(y, m - 1, d);
  }

  function isoDate(date) {
    return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
  }

  function shiftDate(iso, days) {
    const d = localDate(iso);
    d.setDate(d.getDate() + days);
    return isoDate(d);
  }

  const today = () => isoDate(new Date());

  function dayName(iso, long) {
    if (iso === today()) return "Today";
    if (iso === shiftDate(today(), -1)) return "Yesterday";
    return localDate(iso).toLocaleDateString("en-GB", long
      ? { weekday: "long", day: "numeric", month: "long" }
      : { weekday: "short", day: "numeric", month: "short" });
  }

  const groupInfo = (id) => state.groups.find((g) => g.id === id) || { id: "neutral", label: "Not counted", color: "var(--neutral)" };
  const activityInfo = (id) => state.activities.find((a) => a.id === id) || null;
  const inGroup = (id) => state.activities.filter((a) => a.group === id);

  // Where the time of a removed label counts now: the label it was given to, or that one's, or its group.
  function countedAs(id) {
    const passed = new Set();
    let at = id;
    for (let gone; (gone = state.removed.find((a) => a.id === at)) && !passed.has(at); at = gone.into || gone.group) passed.add(at);
    return at;
  }

  // A label is an activity, or a whole group when the activity is not known.
  const labelInfo = (group, activity) => activityInfo(activity) || groupInfo(group);
  const byId = (id) => activityInfo(id) || groupInfo(id);

  // A title without the app's own name at its end, which the row shows anyway.
  function pageName(title, app) {
    const text = String(title || "").replace(/^[^\p{L}\p{N}\p{P}]+/u, "") || title || "";
    const [, start, end] = /^(.*\S)\s+[-—–|]\s+([^-—–|]+)$/s.exec(text) || [];
    const name = end && end.toLowerCase().startsWith(String(app).toLowerCase()) ? start : text;
    const letters = (t) => t.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
    return letters(name) === letters(String(app)) ? app : name; // A game's title is often just its name.
  }

  // The title of a window over the name of its app, once if they are the same.
  function titleCell(title, app) {
    const name = pageName(title, app) || app;
    return el("span", { class: "page-title", title, dir: "auto" }, name, name === app ? null : el("small", null, app));
  }

  // "Focus > Coding" is how the file names a category; the words here are shorter.
  function categoryName(name) {
    if (!name || name === "Uncategorized") return "Not sorted yet";
    const [group, ...rest] = String(name).split(" > ");
    if (!rest.length) return group;
    if (rest.join(" > ") === "AI Learned") return group === "Neutral" ? "Guessed as not counted" : "Guessed as " + group;
    return rest.join(" > ");
  }

  // ---------- Controls ----------
  function button(label, onclick, { kind = "", type = "button", ...attrs } = {}) {
    return el("button", { type, class: ("btn " + kind).trim(), onclick, ...attrs }, label);
  }

  // Runs work once per press and shows that it is running, without losing keyboard focus.
  async function busy(node, work) {
    if (node.getAttribute("aria-busy") === "true") return undefined;
    node.setAttribute("aria-busy", "true");
    try {
      return await work();
    } finally {
      node.removeAttribute("aria-busy");
    }
  }

  function segmented(label, options, current, onpick) {
    const group = el("div", { class: "seg", role: "group", "aria-label": label });
    for (const [value, text] of options) {
      group.appendChild(el("button", {
        type: "button", "aria-pressed": String(value === current), data: { value },
        onclick: (evt) => {
          if (evt.currentTarget.getAttribute("aria-pressed") !== "true") onpick(value, group);
        },
      }, text));
    }
    group.set = (value) => {
      for (const b of group.children) b.setAttribute("aria-pressed", String(b.dataset.value === String(value)));
    };
    group.value = () => group.querySelector("[aria-pressed=true]")?.dataset.value;
    return group;
  }

  function select(options, value, attrs) {
    const node = el("select", { class: "input", ...attrs });
    for (const option of options) {
      if (option.options) {
        node.appendChild(el("optgroup", { label: option.label }, option.options.map(([v, t]) => el("option", { value: v }, t))));
      } else {
        node.appendChild(el("option", { value: option[0] }, option[1]));
      }
    }
    if (value !== undefined) node.value = value;
    return node;
  }

  const toggle = (attrs) => el("input", { type: "checkbox", role: "switch", class: "switch", ...attrs });

  // A number with buttons on both sides and its unit after it.
  function stepper({ min, max, step = 1, unit, label }) {
    const input = el("input", { type: "number", class: "input", min, max, step: 1, required: true, inputmode: "numeric", "aria-label": label });
    const move = (by) => {
      const now = Number(input.value);
      const next = Math.min(max, Math.max(min, Math.round((Number.isFinite(now) ? now : min) / step + by) * step || min));
      if (next === now) return;
      input.value = String(next);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new CustomEvent("stepped", { bubbles: true }));
    };
    const node = el("span", { class: "stepper" },
      el("button", { type: "button", class: "btn icon", "aria-label": "Less: " + label, onclick: () => move(-1) }, icon("minus")),
      input,
      el("button", { type: "button", class: "btn icon", "aria-label": "More: " + label, onclick: () => move(1) }, icon("plus")),
      unit ? el("span", { class: "unit" }, unit) : null);
    node.input = input;
    node.problem = () => (input.checkValidity() ? "" : "Use a whole number from " + min + " to " + max + ".");
    node.disable = (off) => node.querySelectorAll("button, input").forEach((n) => { n.disabled = off; });
    return node;
  }

  // The first press asks, the second one does it. No press, or Cancel, changes nothing.
  function confirmButton(label, question, work, attrs = {}) {
    const wrap = el("span", { class: "confirm" });
    let timer = 0;
    const rest = (focus) => {
      window.clearTimeout(timer);
      const start = button(label, ask, { kind: "danger", ...attrs });
      clear(wrap, start);
      if (focus) start.focus();
    };
    const ask = () => {
      const asked = Date.now();
      const yes = button(question, () => {
        if (Date.now() - asked < 500) return; // The second half of a double click is not an answer.
        busy(yes, async () => {
          window.clearTimeout(timer);
          await work();
          if (wrap.isConnected) rest(wrap.contains(document.activeElement));
        });
      }, { kind: "danger armed" });
      const no = button("Cancel", () => rest(true));
      clear(wrap, yes, no);
      yes.focus();
      announce(question + " Press again to confirm.");
      timer = window.setTimeout(() => rest(wrap.contains(document.activeElement)), 8000);
    };
    wrap.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape" && wrap.children.length > 1) rest(true);
    });
    rest();
    return wrap;
  }

  function disclosure(title, ...children) {
    return el("details", { class: "more" }, el("summary", null, icon("chevron"), title), el("div", { class: "more-body" }, children));
  }

  function dataTable(caption, heads, rows) {
    return disclosure("Show as a table", el("div", { class: "table-wrap" }, el("table", null,
      el("caption", { class: "sr-only" }, caption),
      el("thead", null, el("tr", null, heads.map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", null, rows.map(([first, ...cells]) => el("tr", null, el("th", { scope: "row" }, first), cells.map((c) => el("td", null, c))))))));
  }

  function problem(what, err, retry) {
    const again = button("Try again", () => busy(again, retry));
    return el("div", { class: "empty", role: "alert" }, el("strong", null, "Could not load " + what),
      el("p", null, String(err?.message || err)), again);
  }

  // ---------- Messages ----------
  let toastTimer = 0;
  function toast(text, { undo, error } = {}) {
    const node = $("toast");
    const hide = () => { node.hidden = true; };
    window.clearTimeout(toastTimer);
    clear(node, el("span", null, text), undo ? el("button", {
      type: "button", class: "btn", onclick: (evt) => busy(evt.currentTarget, async () => { await undo(); }),
    }, icon("undo"), "Undo") : null,
    el("button", { type: "button", class: "btn icon", "aria-label": "Close message", onclick: hide }, icon("close")));
    node.classList.toggle("error", Boolean(error));
    node.hidden = false;
    const later = () => {
      toastTimer = window.setTimeout(() => (node.matches(":hover, :focus-within") ? later() : hide()), undo || error ? 9000 : 4000);
    };
    later();
  }

  function announce(text) {
    $("announce").textContent = "";
    window.setTimeout(() => { $("announce").textContent = text; }, 30);
  }

  // ---------- Tooltip ----------
  function showTip(x, y, title, lines) {
    const tip = $("tip");
    clear(tip, el("strong", { dir: "auto" }, title), lines.filter(Boolean).map((line) => el("div", null, line)));
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    const left = Math.min(Math.max(8, x - box.width / 2), document.documentElement.clientWidth - box.width - 8);
    const top = y - box.height - 12 > 8 ? y - box.height - 12 : y + 20;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  const hideTip = () => { $("tip").hidden = true; };

  function withTip(node, title, lines) {
    const at = () => {
      const box = node.getBoundingClientRect();
      showTip(box.left + box.width / 2, box.top, title, lines);
    };
    node.addEventListener("pointerenter", at);
    node.addEventListener("focus", at);
    node.addEventListener("pointerleave", hideTip);
    node.addEventListener("blur", hideTip);
    return node;
  }

  // ---------- Server ----------
  async function api(path, body) {
    let resp;
    try {
      resp = await fetch(path, body === undefined ? { cache: "no-store" } : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
    } catch (_) {
      setOffline(true);
      throw Object.assign(new Error("FocusGuard is not answering. Open the Dashboard again from the bar."), { offline: true });
    }
    setOffline(false);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Something went wrong (" + resp.status + ").");
    return data;
  }

  function setOffline(off) {
    const was = !$("offline").hidden;
    $("offline").hidden = !off;
    if (was && !off) window.setTimeout(refresh, 0);
  }

  async function loadTheme() {
    const theme = await api("/api/theme");
    const style = document.documentElement.style;
    for (const [key, value] of Object.entries(theme)) {
      if (key === "color-scheme") style.colorScheme = value;
      else if (/^[a-z-]+$/.test(key) && /^#[0-9a-f]{6}$/i.test(value)) style.setProperty("--" + key, value);
    }
  }

  // Each part of the page loads and fails alone, and keeps what it showed before.
  const latest = {};
  function takeConfig(res) {
    state.config = res.config;
    state.skippedLimits = res.skippedLimits;
  }

  async function load(name, what, path, done) {
    const turn = (latest[name] = (latest[name] || 0) + 1);
    const views = { day: "today", trends: "trends", coach: "trends", insights: "trends", review: "teach", config: "settings" };
    const node = $("view-" + (views[name] || "today"));
    node.setAttribute("aria-busy", "true");
    try {
      const data = await api(path);
      if (turn !== latest[name]) return; // A newer answer is on its way or already here.
      state.failed[name] = null;
      done(data);
    } catch (err) {
      if (turn !== latest[name]) return;
      state.failed[name] = { what, err };
      if (state[name] && !err.offline) toast(err.message, { error: true });
    }
    node.removeAttribute("aria-busy");
  }

  const loadDay = () => {
    const path = "/api/overview?range=today&date=" + state.date;
    return load("day", "this day", path, (data) => { state.day = data; }).then(renderToday);
  };
  const loadReview = () => load("review", "the windows to check", "/api/insights?days=7", (data) => { state.review = data; }).then(renderTeach);
  const loadTrends = () => {
    const days = state.days;
    const keep = (name) => (data) => { state[name] = data; };
    return Promise.all([
      load("trends", "your trends", "/api/overview?range=" + (days === 30 ? "month" : "week"), keep("trends")),
      load("insights", "your hours", "/api/insights?days=" + days, keep("insights")),
      load("coach", "your sessions", "/api/coach?days=" + days, keep("coach")),
    ]).then(renderTrends);
  };
  const loadSettings = async () => {
    await load("config", "your settings", "/api/config?with=skipped", takeConfig);
    state.apps = (await api("/api/apps").catch(() => ({ apps: state.apps }))).apps;
    state.sounds = await api("/api/sounds").catch(() => state.sounds);
    renderSettings();
    syncSettings();
    renderGuide();
    renderTeach();
  };

  async function refresh() {
    state.loadedAt = Date.now();
    if (state.onToday) state.date = today(); // Past midnight, today is another day.
    await loadLabels().catch(() => {}); // First, because everything is drawn with them.
    await Promise.all([loadDay(), loadReview(), state.trends || state.view === "trends" ? loadTrends() : null, loadSettings()]);
    renderGuide();
  }

  async function loadLabels() {
    const data = await api("/api/activities");
    const same = (key) => JSON.stringify(state[key]) === JSON.stringify(data[key]);
    if (["groups", "activities", "removed", "labelRules"].every(same)) return;
    Object.assign(state, { groups: data.groups, activities: data.activities, removed: data.removed || [], labelRules: data.labelRules || {} });
    document.querySelectorAll("select[data-labels]").forEach((node) => node.refill());
  }

  // ---------- Labels: say what an app or a page was ----------
  const targetKey = (t) => [t.scope, t.app, t.title || ""].join("\n");

  async function teach(target, label, { undo } = {}) {
    let out;
    try {
      out = await api("/api/ml/teach", { app: target.app, title: target.title || "", scope: target.scope, label, undo });
    } catch (err) {
      toast(err.message, { error: true });
      if (undo) focusTarget(target, true); // The new message took the Undo button away.
      return false;
    }
    await Promise.all([loadDay(), loadReview(), state.trends ? loadTrends() : null, target.scope === "app" ? loadSettings() : null]);
    const name = target.scope === "app" ? target.name : "This page";
    if (undo) {
      toast("Undone");
      focusTarget(target, true);
    } else {
      const text = label === "auto" ? "FocusGuard decides again" : name + " now counts as " + inline(byId(label).label);
      const kept = out.keptPages ? ". " + plural(out.keptPages, "page keeps", "pages keep") + " the label you gave " + (out.keptPages === 1 ? "it" : "them") : "";
      toast(text + kept, {
        // The label goes along in case the server was started again and no longer knows what this one changed.
        undo: out.undo ? () => teach(target, out.previous || "auto", { undo: out.undo }) : null,
      });
    }
    return true;
  }

  let menuAnchor = null;
  function closeMenu(refocus) {
    const menu = $("menu");
    if (menu.hidden) return;
    menu.hidden = true;
    menuAnchor?.setAttribute("aria-expanded", "false");
    if (refocus) menuAnchor?.focus();
    menuAnchor = null;
  }

  function openMenu(anchor, target) {
    if (menuAnchor === anchor) {
      closeMenu(true);
      return;
    }
    closeMenu();
    menuAnchor = anchor;
    const menu = $("menu");
    const current = target.taught || (target.sure && !target.unsorted) ? target.activity || target.group : null;
    const item = (id, label, color) => el("button", {
      type: "button", role: "menuitemradio", "aria-checked": String(id === current), tabindex: -1, data: { label: id },
      onclick: () => {
        closeMenu(true);
        busy(anchor, () => teach(target, id)).then(() => focusTarget(target));
      },
    }, color ? swatch(color) : icon("undo"), el("span", { dir: "auto" }, label), id === current ? icon("check") : null);

    clear(menu,
      el("div", { class: "menu-head" },
        el("strong", null, target.scope === "app" ? "What is " + target.name + "?" : "What was this page?"),
        el("span", null, target.scope === "app" ? "The whole app, past and future" : target.title)),
      el("div", { class: "menu-groups" }, ["work", "play"].map((group) => el("div", { role: "group", "aria-label": groupInfo(group).label },
        el("span", { class: "menu-label", "aria-hidden": "true" }, groupInfo(group).label),
        inGroup(group).map((a) => item(a.id, a.label, a.color))))),
      el("div", { class: "menu-foot", role: "group", "aria-label": "Other" },
        el("div", { class: "menu-neutral" },
          inGroup("neutral").map((a) => item(a.id, a.label, a.color)),
          item("neutral", groupInfo("neutral").label, groupInfo("neutral").color)),
        target.taught ? item("auto", "Let FocusGuard decide", "") : null,
        el("button", { type: "button", role: "menuitem", class: "menu-edit", tabindex: -1, onclick: () => { closeMenu(); window.location.hash = "settings/labels"; } }, "Edit labels")));
    menu.setAttribute("aria-label", target.scope === "app" ? "What is " + target.name : "What was this page");
    menu.hidden = false;
    anchor.setAttribute("aria-expanded", "true");
    const at = anchor.getBoundingClientRect();
    const box = menu.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    const below = at.bottom + 6 + box.height <= window.innerHeight - 8;
    menu.style.left = Math.max(8, Math.min(at.right - box.width, width - box.width - 8)) + "px";
    menu.style.top = Math.max(8, below ? at.bottom + 6 : Math.min(at.top - box.height - 6, window.innerHeight - box.height - 8)) + "px";
    (menu.querySelector("[aria-checked=true]") || menu.querySelector("button")).focus();
  }

  function menuKeys(evt) {
    const items = [...$("menu").querySelectorAll("button")];
    const now = items.indexOf(document.activeElement);
    const go = { ArrowDown: now + 1, ArrowUp: now - 1, Home: 0, End: items.length - 1 }[evt.key];
    if (go !== undefined) {
      evt.preventDefault();
      items[(go + items.length) % items.length].focus();
    } else if (evt.key === "ArrowRight" || evt.key === "ArrowLeft") {
      // The nearest one in the other column, whatever part of the menu it is in.
      const here = document.activeElement.getBoundingClientRect();
      const [to] = items.map((node) => ({ node, box: node.getBoundingClientRect() }))
        .filter(({ box }) => (evt.key === "ArrowRight" ? box.left >= here.right : box.right <= here.left))
        .sort((a, b) => Math.abs(a.box.top - here.top) - Math.abs(b.box.top - here.top));
      evt.preventDefault();
      to?.node.focus();
    } else if (evt.key === "Escape" || evt.key === "Tab") {
      evt.preventDefault();
      closeMenu(true);
    }
  }

  const ownControl = (view, target) => [...view.querySelectorAll("[data-key]")].find((n) => n.dataset.key === targetKey(target));

  // What stands in for an app or page whose own row is not in the page shown.
  function nearControl(view, target) {
    const find = (selector, wanted) => [...view.querySelectorAll(selector)].find(wanted);
    const same = (n) => n.dataset.app === target.app;
    const asked = find(".ask, .review", (n) => same(n) && (target.scope === "app" || n.dataset.title === target.title));
    const app = find(".app", same); // A page is out of sight while its browser is closed.
    return asked?.querySelector(".choice")
      || app?.querySelector(".app-row button.pill") || app?.querySelector("button.app-open")
      || view.querySelector("input[type=search]")
      || view.querySelector(".block-head [aria-pressed=true], [data-focus=teach-all], .choice");
  }

  // Gives the keyboard a place again when what it was on is gone. Never leaves it on nothing.
  function focusTarget(target, undone) {
    if (document.activeElement && document.activeElement !== document.body) return;
    const view = $("view-" + state.view);
    const node = ownControl(view, target) || (undone && nearControl(view, target)) || $("main");
    node.focus({ preventScroll: true });
    // Undo sits at the bottom, so the keyboard may have come a long way from the row.
    if (!undone || node === $("main") || !node.matches(":focus-visible")) return;
    const box = node.getBoundingClientRect();
    if (box.top < document.querySelector(".topbar").offsetHeight || box.bottom > window.innerHeight - 84) node.scrollIntoView({ block: "center" });
  }

  // The label of an app or page. Press it to change it.
  function labelPill(target) {
    const info = labelInfo(target.group, target.activity);
    const text = inline(info.label);
    const mixed = target.mixed && !target.unsorted;
    const pill = el("button", {
      type: "button", class: "pill" + (target.unsorted ? " unsorted" : ""), "aria-haspopup": "menu", "aria-expanded": "false",
      data: { key: targetKey(target) }, title: target.unsorted ? "Press to say what this is" : (mixed ? "Mostly " : "") + text + (target.taught ? ". You chose this. Press to change it" : ". Press to change it"),
      "aria-label": (target.scope === "app" ? target.name : target.title) + ": " + (target.unsorted ? "not sorted yet" : (mixed ? "mostly " : "") + text) + ". Change",
      onclick: () => openMenu(pill, target),
    }, target.unsorted ? null : mixed ? swatchStack(target.mixed) : swatch(info.color), el("span", { dir: "auto" }, target.unsorted ? "What is this?" : info.label), icon("down", 14));
    return pill;
  }

  // The same choices as buttons, where the question is the main thing on screen.
  // The guess may be one of them, or only a group, whose name then stands out.
  function choices(onpick, guess, grouped) {
    const chip = (id, label, color) => {
      const node = el("button", {
        type: "button", class: "choice" + (id === guess ? " guess" : ""), onclick: () => busy(node, () => onpick(id)),
      }, swatch(color), el("span", { dir: "auto" }, label), id === guess ? [" ", el("small", null, "my guess")] : null);
      return node;
    };
    const of = (group) => [
      ...inGroup(group).map((a) => chip(a.id, a.label, a.color)),
      group === "neutral" ? chip("neutral", groupInfo("neutral").label, groupInfo("neutral").color) : null,
    ];
    if (!grouped) return el("div", { class: "choices" }, ["work", "play", "neutral"].map(of));
    return el("div", { class: "choice-groups" }, ["work", "play", "neutral"].map((group) => el("div", { class: "choice-row", role: "group", "aria-label": groupInfo(group).label + (group === guess ? ", my guess" : "") },
      el("span", { class: "choice-label" + (group === guess && group !== "neutral" ? " guess" : ""), "aria-hidden": "true" }, group === "neutral" ? "Neither" : groupInfo(group).label),
      el("div", { class: "choices" }, of(group), group === guess && group !== "neutral" ? el("small", { class: "quiet" }, "my guess is one of these") : null))));
  }

  // ---------- Shared parts of Today and Trends ----------
  function partsBar(parts, whole, { tips } = {}) {
    const bar = el("div", { class: "parts", role: tips ? "img" : null, "aria-hidden": tips ? null : "true" });
    if (tips) bar.setAttribute("aria-label", parts.map((p) => p.label + " " + duration(p.seconds)).join(", "));
    for (const part of parts) {
      const seg = el("i", { style: { "flex-grow": part.seconds, background: part.color } });
      if (tips) withTip(seg, part.label, [duration(part.seconds) + ", " + percent(part.seconds, whole) + "% of your time"]);
      bar.appendChild(seg);
    }
    return bar;
  }

  // Seconds per label of one group, with whatever has no activity last.
  function groupParts(summary, group) {
    const total = Number(summary[{ work: "workSec", play: "playSec", neutral: "neutralSec" }[group]] || 0);
    const named = inGroup(group).map((a) => ({ label: a.label, color: a.color, seconds: Number(summary.activities?.[a.id] || 0) }));
    const rest = total - named.reduce((sum, p) => sum + p.seconds, 0);
    const info = groupInfo(group);
    return { total, named: named.filter((p) => p.seconds > 0), all: [...named, { label: info.label, color: info.color, seconds: rest > 2 ? rest : 0 }].filter((p) => p.seconds > 0) };
  }

  function splitSection(title, data, notes) {
    const { summary } = data;
    const groups = ["work", "play", "neutral"].map((id) => ({ id, ...groupInfo(id), ...groupParts(summary, id) }));
    const whole = groups.reduce((sum, g) => sum + g.total, 0);
    const categories = (data.categories || []).filter((c) => c.seconds >= 60);
    return el("section", { class: "block" },
      el("h2", null, title),
      partsBar(groups.flatMap((g) => g.all), whole, { tips: true }),
      el("div", { class: "split" }, groups.map((g) => el("div", { class: "split-group" },
        el("div", { class: "split-head" }, el("h3", null, g.label), el("span", { class: "num" }, duration(g.total))),
        el("ul", null, g.named.map((p) => el("li", null, swatch(p.color), el("span", { dir: "auto" }, p.label), el("span", { class: "num" }, duration(p.seconds))))),
        (notes[g.id] || []).filter(Boolean).map((note) => el("p", { class: "quiet" }, note))))),
      categories.length ? disclosure("Show by category", el("ul", { class: "plain-list" }, categories.map((c) => el("li", null,
        swatch(groupInfo(c.group).color), el("span", { class: "grow" }, categoryName(c.name)),
        el("span", { class: "num" }, duration(c.seconds)), el("span", { class: "num quiet" }, percent(c.seconds, whole) + "%"))))) : null);
  }

  function unsortedNote(data) {
    const seconds = data.apps.reduce((sum, a) => sum + (a.app ? a.unsortedSec : 0), 0);
    return seconds >= 60 ? duration(seconds) + " of it not sorted yet" : "";
  }

  // Every app with its time and its label, and the pages inside when opened.
  function appsSection(id, title, data) {
    const ui = (state.lists[id] ||= { query: "", all: false, by: "apps", open: new Set() });
    const apps = data.apps || [];
    const body = el("ul", { class: "apps" });
    const more = el("div", { class: "list-more" });
    const most = Math.max(1, ...apps.map((a) => a.seconds));

    const pageRow = (app, page, named) => el("li", { class: "page" },
      named ? titleCell(page.title, app.name) : el("span", { class: "page-title", title: page.title, dir: "auto" }, pageName(page.title, app.name)),
      el("span", { class: "num" }, duration(page.seconds)),
      page.private ? el("span", { class: "quiet" }, "Private") : labelPill({
        scope: "title", app: app.app, title: page.title, name: app.name, group: page.group, activity: page.activity,
        taught: page.taught, unsorted: page.unsortedSec > page.seconds / 2, sure: page.unsortedSec === 0,
      }));

    const appRow = (app, pages, open) => {
      const parts = app.parts.map((p) => ({ ...labelInfo(p.group, p.activity), seconds: p.seconds }));
      const canOpen = app.app !== "" && app.pages.length > 0;
      const flip = () => {
        if (ui.open.has(app.app)) ui.open.delete(app.app);
        else ui.open.add(app.app);
        draw();
        [...body.querySelectorAll("[data-open]")].find((n) => n.dataset.open === app.app)?.focus();
      };
      const bar = partsBar(parts, app.seconds);
      bar.style.setProperty("--share", Math.max(0.01, app.seconds / most));
      const name = [el("span", { class: "app-name", dir: "auto" }, app.name), app.pageCount > 1 ? el("span", { class: "quiet" }, app.browser ? plural(app.pageCount, "page") : plural(app.pageCount, "window")) : null];
      return el("li", { class: "app" + (open ? " open" : ""), data: { app: app.app } },
        el("div", { class: "app-row" },
          canOpen ? el("button", { type: "button", class: "app-open", "aria-expanded": String(open), data: { open: app.app }, title: app.app, onclick: flip }, icon("chevron"), name)
            : el("span", { class: "app-open still" }, name),
          el("span", { class: "num" }, duration(app.seconds)),
          app.app === "" ? el("span", { class: "quiet pill-space" }, groupInfo("neutral").label)
            : app.browser ? button([swatchStack(parts), open ? "Hide pages" : "Label pages"], flip, { class: "pill", "aria-expanded": String(open), "aria-label": app.name + ": " + (open ? "hide pages" : "label its pages") })
              : labelPill({
                scope: "app", app: app.app, name: app.name, group: app.group, activity: app.activity, taught: app.taught,
                mixed: parts.length > 1 && parts[0].seconds < app.seconds * 0.95 ? parts : null, unsorted: app.unsortedSec > app.seconds / 2, sure: parts.length === 1,
              })),
        bar,
        open ? el("div", { class: "pages" },
          el("ul", null, pages.map((page) => pageRow(app, page))),
          el("p", { class: "quiet" }, app.pageCount > app.pages.length ? "The " + app.pages.length + " longest of " + app.pageCount + ". " : "", "App id: ", el("code", null, app.app))) : null);
    };

    // The longest pages of all apps together, each with its app under it.
    const allPages = apps.flatMap((app) => app.pages.map((page) => ({ app, page }))).sort((a, b) => b.page.seconds - a.page.seconds);

    const draw = () => {
      const q = ui.query.trim().toLowerCase();
      const has = (...words) => words.some((w) => String(w || "").toLowerCase().includes(q));
      const showMore = (count) => clear(more, !q && count > 8 ? button(ui.all ? "Show fewer" : "Show all " + count, () => {
        ui.all = !ui.all;
        draw();
        more.querySelector("button")?.focus();
      }) : null);
      if (ui.by === "pages") {
        const found = allPages.filter(({ app, page }) => !q || has(page.title, app.name, labelInfo(page.group, page.activity).label)).slice(0, 40);
        clear(body, (q || ui.all ? found : found.slice(0, 8)).map(({ app, page }) => pageRow(app, page, true)));
        if (!found.length) body.appendChild(el("li", { class: "quiet" }, "Nothing matches “" + ui.query + "”."));
        showMore(found.length);
        return;
      }
      const found = apps.map((app) => {
        const names = has(app.name, app.app, ...app.parts.map((p) => labelInfo(p.group, p.activity).label));
        const pages = app.pages.filter((p) => has(p.title));
        return !q || names ? { app, pages: app.pages, open: ui.open.has(app.app) } : pages.length ? { app, pages, open: true } : null;
      }).filter(Boolean);
      const shown = q || ui.all ? found : found.slice(0, 8);
      clear(body, shown.map(({ app, pages, open }) => appRow(app, pages, open)));
      if (!found.length) body.appendChild(el("li", { class: "quiet" }, "Nothing matches “" + ui.query + "”."));
      showMore(found.length);
    };
    draw();
    return el("section", { class: "block", "aria-label": title },
      el("div", { class: "block-head" }, segmented("List", [["apps", "Apps"], ["pages", "Pages"]], ui.by, (by, group) => { ui.by = by; ui.all = false; group.set(by); draw(); }), apps.length > 4 ? el("input", {
        type: "search", class: "input search", id: "find-" + id, placeholder: "Find an app or page", "aria-label": "Find an app or page", value: ui.query,
        oninput: (evt) => { ui.query = evt.target.value; draw(); },
      }) : null),
      body, more);
  }

  const swatchStack = (parts) => el("span", { class: "stack" }, parts.slice(0, 3).map((p) => swatch(p.color)));

  // Puts new content in a view without losing the place of the keyboard, open parts, or typed text.
  function show(viewId, ...content) {
    const view = $("view-" + viewId);
    const active = view.contains(document.activeElement) ? document.activeElement : null;
    const nameOf = (n) => n.dataset.key || n.dataset.focus || n.id;
    const key = active && nameOf(active);
    const caret = active?.matches("input[type=search], input[type=text]") ? active.selectionStart : null;
    const typed = [...view.querySelectorAll("input[id]")].map((n) => [n.id, n.value, n.checked]);
    const opened = [...view.querySelectorAll("details[open] > summary")].map((n) => n.textContent);
    const scroll = window.scrollY;
    clear(view, content);
    for (const n of view.querySelectorAll("details > summary")) if (opened.includes(n.textContent)) n.parentNode.open = true;
    for (const [id, value, checked] of typed) {
      const input = [...view.querySelectorAll("input")].find((n) => n.id === id);
      if (input) Object.assign(input, { value, checked });
    }
    if (state.view === viewId) window.scrollTo(0, scroll);
    if (!key) return;
    let next = [...view.querySelectorAll("[data-key], [data-focus], [id]")].find((n) => nameOf(n) === key);
    if (next?.disabled) next = next.parentNode.querySelector("button:not(:disabled)");
    next?.focus({ preventScroll: true });
    if (caret !== null) next?.setSelectionRange?.(caret, caret);
  }

  // ---------- Today ----------
  function renderToday() {
    if (state.failed.day && !state.day) {
      show("today", problem(state.failed.day.what, state.failed.day.err, loadDay));
      return;
    }
    const data = state.day;
    if (!data) return;
    const { summary, playBank: bank, streaks } = data;
    const isToday = data.date === today();
    const counted = summary.workSec + summary.playSec;
    const earns = bank.enabled !== false;

    const head = el("header", { class: "view-head" },
      el("div", null,
        el("h1", null, summary.workSec >= 60 ? [duration(summary.workSec), " of focus"] : summary.activeSec ? "No focus time yet" : "Nothing tracked yet"),
        el("p", { class: "lead" }, summary.activeSec
          ? [duration(summary.playSec), " of chill", isToday && earns ? [", ", bank.remainingSec > 0 ? duration(bank.remainingSec) + " left to spend" : "none left to spend"] : null, "."]
          : isToday ? el("span", { class: "while-on" }, "Use the computer as usual and your day shows up here.") : "FocusGuard did not see any activity on this day.")),
      el("div", { class: "stepper-day", role: "group", "aria-label": "Day" },
        el("button", {
          type: "button", class: "btn icon", "aria-label": "Day before", data: { focus: "day-before" },
          disabled: !data.firstDate || data.date <= data.firstDate, onclick: () => openDay(shiftDate(state.date, -1)),
        }, icon("left")),
        el("strong", { "aria-live": "polite" }, dayName(data.date)),
        el("button", {
          type: "button", class: "btn icon", "aria-label": "Day after", data: { focus: "day-after" }, disabled: isToday, onclick: () => openDay(shiftDate(state.date, 1)),
        }, icon("chevron"))));

    if (!summary.activeSec && !summary.afkSec) {
      show("today", head);
      return;
    }
    show("today", head, isToday ? nextStep(data) : null,
      dayRibbon(data, isToday),
      el("div", { class: "columns" },
        splitSection("Where the time went", data, {
          work: [
            streaks.longestFocusMin >= 1 ? "Longest stretch " + minutes(streaks.longestFocusMin) + (streaks.currentStreakMin >= 1 ? ", now at " + minutes(streaks.currentStreakMin) : "") : "",
            counted > 0 ? percent(summary.workSec, counted) + "% focus, " + (100 - percent(summary.workSec, counted)) + "% chill" : "",
          ],
          play: [earns ? duration(bank.remainingSec) + (isToday ? " left of " : " unused of ") + duration(bank.earnedSec) + (bank.mode === "fixed" ? "" : " earned") : "Chill bank is off"],
          neutral: [unsortedNote(data), summary.afkSec >= 60 ? "Away " + duration(summary.afkSec) : ""],
        }),
        appsSection("day", "Apps", data)));
  }

  // The one thing worth doing now, or nothing.
  function nextStep(data) {
    const asks = [];
    for (const app of data.apps) {
      if (app.app === "" || app.taught) continue;
      if (!app.browser) asks.push({ scope: "app", app: app.app, name: app.name, seconds: app.unsortedSec, guess: app.guess });
      else for (const page of app.pages) asks.push({ scope: "title", app: app.app, name: app.name, title: page.title, seconds: page.unsortedSec, guess: page.guess });
    }
    const ask = asks.filter((a) => a.seconds >= 300 && !state.dismissed.has(targetKey(a))).sort((a, b) => b.seconds - a.seconds)[0];
    if (ask) {
      return el("section", { class: "ask", "aria-label": "Question", data: { app: ask.app, title: ask.title || "" } },
        el("div", { class: "ask-head" },
          el("p", null, el("strong", { dir: "auto" }, pageName(ask.title, ask.name) || ask.name), " took " + duration(ask.seconds) + ". What was it?"),
          button("Not now", () => { state.dismissed.add(targetKey(ask)); renderToday(); $("main").focus({ preventScroll: true }); }, { kind: "bare" })),
        choices((label) => teach(ask, label).then(() => focusTarget(ask)), ask.guess, state.activities.length > 6));
    }
    const bank = data.playBank;
    if (bank.enabled !== false && bank.remainingSec <= 0 && bank.usedSec > 0) {
      const earn = state.config?.playBank?.earnMinutesPerWorkHour;
      return el("p", { class: "note" }, "Your chill time is used up." + (bank.mode === "ratio" && earn > 0 && bank.earnedSec < bank.capSec ? " One hour of focus earns " + minutes(earn) + " more." : ""));
    }
    return null;
  }

  function openDay(iso) {
    state.date = iso > today() ? today() : iso;
    state.onToday = state.date === today();
    delete state.lists.day;
    if (state.view !== "today") window.location.hash = "today";
    return loadDay();
  }

  // The day as one line: focus rises above it, chill hangs below it.
  function dayRibbon(data, isToday) {
    const dayStart = localDate(data.date).getTime() / 1000;
    let spans = (data.timeline || []).filter((s) => s.endTs > s.startTs);
    const hour = (ts) => (ts - dayStart) / 3600;
    // Being away overnight is not part of the day worth drawing.
    const here = spans.filter((s) => !s.isAfk);
    if (!here.length) return null;
    const last = isToday ? Date.now() / 1000 : here[here.length - 1].endTs;
    let from = Math.floor(hour(here[0].startTs));
    let to = Math.max(from + 1, Math.ceil(hour(last)));
    if (to - from < 4) to = Math.min(24, from + 4);
    if (to - from < 4) from = to - 4;
    spans = spans.filter((s) => hour(s.endTs) > from && hour(s.startTs) < to);
    const length = to - from;
    const place = (ts) => ((hour(ts) - from) / length) * 100;

    const kinds = { work: "up", play: "down" };
    const marks = spans.map((s) => {
      const left = place(s.startTs);
      const kind = s.isAfk ? "away" : kinds[s.group] || "flat";
      return el("i", { class: "mark " + kind, style: { left: left + "%", width: place(s.endTs) - left + "%" } });
    });
    const step = [1, 2, 3, 4, 6].find((n) => length / n <= 8) || 6;
    const ticks = [];
    for (let h = Math.ceil(from / step) * step; h <= to; h += step) ticks.push(h);

    const cursor = el("i", { class: "cursor", hidden: true });
    const now = isToday ? el("i", { class: "now", style: { left: Math.min(100, place(last)) + "%" } }) : null;
    const track = el("div", {
      class: "ribbon", role: "img", tabindex: 0,
      "aria-label": dayName(data.date, true) + " from " + String(from).padStart(2, "0") + ":00: " + duration(data.summary.workSec) + " focus, "
        + duration(data.summary.playSec) + " chill, " + duration(data.summary.neutralSec) + " not counted. Use the arrow keys to go through it.",
    }, ticks.map((h) => el("i", { class: "tick", style: { left: ((h - from) / length) * 100 + "%" } })), el("i", { class: "base" }), marks, now, cursor);

    let at = -1;
    const point = (i) => {
      at = i;
      const s = spans[i];
      const box = track.getBoundingClientRect();
      const middle = (place(s.startTs) + place(s.endTs)) / 2;
      cursor.hidden = false;
      cursor.style.left = middle + "%";
      const others = Number(s.merged || 1) - 1;
      const info = labelInfo(s.group, s.activity);
      showTip(box.left + (box.width * middle) / 100, box.top, s.isAfk ? "Away" : info.label, [
        s.isAfk ? "" : s.name + (s.title && s.title !== s.name ? ": " + s.title : ""),
        others > 0 ? "and " + plural(others, "more window") : "",
        clock(s.startTs) + " to " + clock(s.endTs) + ", " + duration(s.endTs - s.startTs),
      ]);
    };
    const leave = () => { cursor.hidden = true; hideTip(); };
    track.addEventListener("pointermove", (evt) => {
      const box = track.getBoundingClientRect();
      const ts = dayStart + (from + ((evt.clientX - box.left) / box.width) * length) * 3600;
      let best = 0;
      let gap = Infinity;
      spans.forEach((s, i) => {
        const d = Math.max(s.startTs - ts, ts - s.endTs, 0);
        if (d < gap) { gap = d; best = i; }
      });
      // Blank time stays blank: only a near miss counts.
      if (gap <= (length * 3600 * 6) / box.width) point(best);
      else leave();
    });
    track.addEventListener("pointerleave", leave);
    track.addEventListener("blur", leave);
    track.addEventListener("keydown", (evt) => {
      const go = { ArrowRight: at + 1, ArrowLeft: at < 0 ? spans.length - 1 : at - 1, Home: 0, End: spans.length - 1 }[evt.key];
      if (go === undefined) return;
      evt.preventDefault();
      point(Math.max(0, Math.min(spans.length - 1, go)));
    });

    return el("section", { class: "ribbon-box", "aria-label": "Your day by the hour" },
      el("div", { class: "ribbon-side", "aria-hidden": "true" }, el("span", null, "Focus"), el("span", null, "Chill")),
      track,
      el("div", { class: "ribbon-hours", "aria-hidden": "true" }, ticks.map((h) => el("span", {
        style: { left: ((h - from) / length) * 100 + "%" }, class: h === from ? "first" : h === to ? "last" : null,
      }, String(h).padStart(2, "0") + ":00"))));
  }

  // ---------- Trends ----------
  function renderTrends() {
    const picker = segmented("Range", [[7, "7 days"], [30, "30 days"]], state.days, (days, group) => {
      state.days = days;
      group.set(days);
      loadTrends();
    });
    [...picker.children].forEach((b) => { b.dataset.focus = "days-" + b.dataset.value; });
    const data = state.trends;
    if (!data) {
      show("trends", state.failed.trends ? problem(state.failed.trends.what, state.failed.trends.err, loadTrends) : loading());
      return;
    }
    const { summary, streaks } = data;
    // Days before the first tracked one are not empty days.
    const series = (data.daily || []).filter((d) => data.firstDate && d.date >= data.firstDate);
    const best = series.reduce((a, b) => (b.workSec > (a?.workSec || 0) ? b : a), null);
    const counted = summary.workSec + summary.playSec;
    const range = "the last " + (data.range === "month" ? 30 : 7) + " days";

    const head = el("header", { class: "view-head" },
      el("div", null,
        el("h1", null, summary.workSec >= 60 ? duration(summary.workSec) + " of focus" : summary.activeSec ? "No focus time yet" : "Nothing tracked yet"),
        el("p", { class: "lead" }, summary.activeSec
          ? "In " + range + "." + (best && series.length > 1 ? " Best day: " + dayName(best.date) + ", " + duration(best.workSec) + "." : "")
          : el("span", { class: "while-on" }, "Use the computer as usual. Your days, your best hours, and what distracts you show up here."))),
      picker);
    if (!summary.activeSec) {
      show("trends", head);
      return;
    }
    show("trends", head,
      el("section", { class: "block" },
        el("div", { class: "block-head" }, el("h2", null, "Day by day"), legend()),
        series.length > 7 ? dayColumns(series) : dayRows(series),
        series.length < (data.daily || []).length ? el("p", { class: "quiet" }, "Tracking started " + dayName(data.firstDate, true) + ".") : null,
        dataTable("Time per day", ["Day", "Focus", "Chill", "Not counted", "Away"], [...series].reverse().map((d) => [
          dayName(d.date), duration(d.workSec), duration(d.playSec), duration(d.neutralSec), duration(d.afkSec)]))),
      el("div", { class: "columns even" }, hoursSection(), triggersSection()),
      el("div", { class: "columns" },
        splitSection("Where the time went", data, {
          work: [
            streaks.longestFocusMin >= 1 ? "Longest stretch " + minutes(streaks.longestFocusMin) + ", usually " + minutes(streaks.avgFocusMin) : "",
            counted > 0 ? percent(summary.workSec, counted) + "% focus, " + (100 - percent(summary.workSec, counted)) + "% chill" : ""],
          neutral: [unsortedNote(data), summary.afkSec >= 60 ? "Away " + duration(summary.afkSec) : ""],
        }),
        appsSection("trends", "Apps", data)),
      coachSection());
  }

  const loading = () => el("p", { class: "quiet loading" }, "Loading…");

  const legend = () => el("div", { class: "legend" }, ["work", "play"].map((g) => el("span", null, swatch(groupInfo(g).color), groupInfo(g).label)));

  function dayTip(d) {
    const line = (group, sec) => groupInfo(group).label + " " + duration(sec) + (inGroup(group).some((a) => d.activities?.[a.id] > 0)
      ? " (" + inGroup(group).filter((a) => d.activities?.[a.id] > 0).map((a) => inline(a.label) + " " + duration(d.activities[a.id])).join(", ") + ")" : "");
    return [line("work", d.workSec), line("play", d.playSec), groupInfo("neutral").label + " " + duration(d.neutralSec)];
  }

  const dayParts = (d) => [["work", d.workSec], ["play", d.playSec]].filter(([, s]) => s > 0);
  const dayLabel = (d) => dayName(d.date) + ": " + dayTip(d).join(", ") + ". Open this day";

  function dayRows(series) {
    const most = Math.max(1, ...series.map((d) => d.workSec + d.playSec));
    return el("div", { class: "day-rows" }, series.map((d) => withTip(el("button", {
      type: "button", class: "day-row", "aria-label": dayLabel(d), onclick: () => openDay(d.date),
    },
    el("span", { class: "day-name" }, dayName(d.date)),
    el("span", { class: "day-bar" }, el("span", { class: "parts", style: { width: ((d.workSec + d.playSec) / most) * 100 + "%" } },
      dayParts(d).map(([g, s]) => el("i", { style: { "flex-grow": s, background: groupInfo(g).color } })))),
    el("span", { class: "num" }, duration(d.workSec))), dayName(d.date, true), dayTip(d))));
  }

  function dayColumns(series) {
    const most = Math.max(1, Math.ceil(Math.max(...series.map((d) => d.workSec + d.playSec)) / 3600));
    const every = Math.max(1, Math.ceil(series.length / 6));
    return el("div", { class: "cols-chart" },
      el("div", { class: "cols-axis", "aria-hidden": "true" }, el("span", null, most + "h"), el("span", null, "0")),
      el("div", { class: "cols" }, series.map((d, i) => withTip(el("button", {
        type: "button", class: "col", "aria-label": dayLabel(d), onclick: () => openDay(d.date),
      },
      el("span", { class: "col-plot" }, dayParts(d).reverse().map(([g, s]) => el("i", { style: { height: (s / 3600 / most) * 100 + "%", background: groupInfo(g).color } }))),
      el("span", { class: "col-label" }, (series.length - 1 - i) % every === 0 ? localDate(d.date).toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "")),
      dayName(d.date, true), dayTip(d)))));
  }

  function hoursSection() {
    const hours = state.insights?.peakHours || [];
    const most = Math.max(...hours.map((h) => h.workSec), 0);
    if (state.failed.insights && !state.insights) return problem(state.failed.insights.what, state.failed.insights.err, loadTrends);
    const top = hours.find((h) => h.workSec === most);
    const span = (h) => String(h).padStart(2, "0") + ":00";
    return el("section", { class: "block" },
      el("h2", null, "Your focus hours"),
      most < 60 ? el("p", { class: "quiet" }, "No focus time in these days yet.") : [
        el("p", { class: "quiet" }, "You focus most between " + span(top.hour) + " and " + span((top.hour + 1) % 24) + "."),
        el("div", { class: "hours", role: "img", "aria-label": "Focus time by hour of the day. Most at " + span(top.hour) }, hours.map((h) => withTip(
          el("div", { class: "hour" + (h === top ? " top" : "") }, el("span", { class: "hour-plot" }, h.workSec > 0 ? el("i", { style: { height: Math.max(3, (h.workSec / most) * 100) + "%" } }) : null),
            el("span", { class: "col-label" }, h.hour % 6 === 0 ? span(h.hour) : "")),
          span(h.hour) + " to " + span((h.hour + 1) % 24), ["Focus " + duration(h.workSec), "Chill " + duration(h.playSec), Math.round(h.productivityPct) + "% of your time was focus"]))),
        dataTable("Time per hour of the day", ["Hour", "Focus", "Chill", "Focus share"], hours.filter((h) => h.workSec + h.playSec > 0).map((h) => [
          span(h.hour), duration(h.workSec), duration(h.playSec), Math.round(h.productivityPct) + "%"])),
      ]);
  }

  function triggersSection() {
    const all = state.insights?.distractionTriggers || [];
    const ui = (state.lists.triggers ||= { all: false });
    const triggers = ui.all ? all : all.slice(0, 5);
    const find = (t) => state.trends?.apps.find((a) => a.app === t.app)?.pages.find((p) => p.title === t.title);
    return el("section", { class: "block" },
      el("h2", null, "What pulls you out of focus"),
      triggers.length ? el("ul", { class: "pull" }, triggers.map((t) => {
        const page = find(t);
        return el("li", { class: "page" },
          titleCell(t.title, t.name),
          el("span", { class: "num" }, plural(t.count, "time")),
          t.title && t.title !== "Private Window" ? labelPill({
            scope: "title", app: t.app, title: t.title, name: t.name, group: page?.group || "play", activity: page?.activity, taught: page?.taught, sure: true,
          }) : null);
      })) : null,
      all.length > 5 ? el("div", null, button(ui.all ? "Show fewer" : "Show all " + all.length, () => { ui.all = !ui.all; renderTrends(); }, { data: { focus: "triggers" } })) : null,
      triggers.length ? null : el("p", { class: "quiet" }, "Nothing yet. Pages that turn focus into chill show up here."));
  }

  // Reminder kinds in the order a day usually brings them, in the user's words.
  const REMINDERS = [
    ["nudge", "Time to do something useful"], ["stand", "Get up"], ["drift", "You drifted"], ["break", "Take the break"], ["resume", "Break is over"],
  ];

  function coachSection() {
    const data = state.coach;
    if (!data) return state.failed.coach ? problem(state.failed.coach.what, state.failed.coach.err, loadTrends) : null;
    const s = data.sessions;
    const kinds = REMINDERS.map(([id, label]) => ({ label, sent: 0, followed: 0, ignored: 0, ...data.reminders[id] }));
    const sent = kinds.reduce((n, k) => n + k.sent, 0);
    const followed = kinds.reduce((n, k) => n + k.followed, 0);
    const title = el("h2", null, "Focus sessions and reminders");
    if (!s.started && !sent) {
      return el("section", { class: "block" }, title, el("p", { class: "quiet" }, "No sessions in these days. Start one from the FocusGuard icon in the bar."));
    }
    const fact = (label, value, note) => el("div", null, el("dt", null, label), el("dd", null, value), note ? el("dd", { class: "quiet" }, note) : null);
    const of = (part, whole) => (whole ? part + " of " + whole : "None yet");
    const outcome = (o) => ({ followed: "Followed", ignored: "Ignored" })[o] || "Undecided";
    return el("section", { class: "block" }, title,
      el("dl", { class: "facts" },
        fact("Sessions finished", of(s.finished, s.started), s.started ? duration(s.focusSec) + " of focus" : ""),
        fact("Breaks taken", of(s.breaksTaken, s.breaksDue)),
        fact("Reminders followed", of(followed, sent)),
        fact("Drifted to chill", duration(s.driftSec), "during sessions")),
      sent ? disclosure("Show each kind of reminder", el("div", { class: "table-wrap" }, el("table", null,
        el("thead", null, el("tr", null, ["Reminder", "Followed", "Ignored", "Undecided"].map((h) => el("th", { scope: "col" }, h)))),
        el("tbody", null, kinds.filter((k) => k.sent).map((k) => el("tr", null, el("th", { scope: "row" }, k.label),
          [k.followed, k.ignored, Math.max(0, k.sent - k.followed - k.ignored)].map((n) => el("td", null, n)))))))) : null,
      disclosure("Show day by day", el("div", { class: "table-wrap" }, el("table", null,
        el("thead", null, el("tr", null, ["Day", "Sessions finished", "Followed", "Ignored"].map((h) => el("th", { scope: "col" }, h)))),
        el("tbody", null, [...data.daily].reverse().filter((d) => d.sessions || d.followed || d.ignored).map((d) => el("tr", null, el("th", { scope: "row" }, dayName(d.date)),
          [d.sessions ? d.finished + " of " + d.sessions : "None", d.followed, d.ignored].map((n) => el("td", null, n)))))))),
      data.recent.length ? disclosure("Show the latest reminders", el("ul", { class: "plain-list" }, data.recent.map((r) => el("li", null,
        el("span", { class: "quiet num" }, dayName(isoDate(new Date(r.ts * 1000))) + " " + clock(r.ts)),
        el("span", { class: "grow" }, (REMINDERS.find(([id]) => id === r.kind) || [0, "Reminder"])[1]),
        el("span", null, outcome(r.outcome)))))) : null);
  }

  // ---------- Teach ----------
  function queueTarget(item, whole) {
    return {
      scope: whole ? "app" : "title", app: item.app, title: whole ? "" : item.title, name: item.name,
      group: item.group, activity: item.activity, unsorted: item.category === "Uncategorized",
    };
  }

  // Worth a question: a minute or more that is not sorted, or a shaky guess.
  const isUnsure = (item) => item.seconds >= 60
    && (item.category === "Uncategorized" || !item.predictedGroup || item.predictedActivityUnsure || item.confidence < 0.9);

  function renderTeach() {
    const guesses = state.review?.reviewQueue || [];
    const queue = guesses.filter(isUnsure);
    if (!state.review) {
      show("teach", state.failed.review ? problem(state.failed.review.what, state.failed.review.err, loadReview) : loading());
      return;
    }
    const item = queue.find((q) => !state.skipped.has(targetKey(queueTarget(q))));
    const ui = (state.lists.teach ||= { all: false });
    show("teach",
      el("header", { class: "view-head" }, el("div", null,
        el("h1", null, item ? "What was this?" : queue.length ? "That is all for now" : "Nothing to check"),
        el("p", { class: "lead" }, item ? "FocusGuard learns from each answer and corrects past time too."
          : queue.length ? "You skipped the rest, and that is fine." : "FocusGuard is sure about what you did this week."))),
      state.config?.ml?.enabled === false ? el("p", { class: "note" }, "Guessing is off, so answers for one page only correct the past. ",
        el("a", { href: "#settings/guessing" }, "Turn it on in Settings")) : null,
      item ? reviewCard(item) : null,
      queue.length && !item ? el("div", { class: "actions" }, button("Show skipped windows", () => { state.skipped.clear(); renderTeach(); })) : null,
      guesses.length ? el("div", { class: "review-all" },
        button(ui.all ? "Hide the list" : "Show the latest guesses", () => { ui.all = !ui.all; renderTeach(); }, { "aria-expanded": String(ui.all), data: { focus: "teach-all" } }),
        ui.all ? el("ul", { class: "pull" }, guesses.map((q) => el("li", { class: "page" },
          titleCell(q.title, q.name),
          el("span", { class: "num" }, duration(q.seconds)),
          labelPill(queueTarget(q))))) : null) : null,
      el("div", { class: "columns even" }, wordsSection(), labelledApps()),
      learnedSection());
  }

  function reviewCard(item) {
    const guess = (!item.predictedActivityUnsure && item.predictedActivity) || item.predictedGroup;
    // Named after the app, so the choice survives a refresh but not a new question.
    const all = item.browser ? null : toggle({ id: "whole-app " + targetKey(queueTarget(item)) });
    const onpick = (label) => teach(queueTarget(item, Boolean(all?.checked)), label).then((ok) => {
      if (ok && state.view === "teach") $("view-teach").querySelector(".choice")?.focus({ preventScroll: true });
    });
    const because = (item.because || []).join(", ");
    const title = pageName(item.title, item.name) || item.name;
    return el("section", { class: "review", "aria-label": "Window to check", data: { app: item.app, title: item.title } },
      el("div", { class: "review-what" },
        el("h2", { dir: "auto", title: item.title }, title),
        el("p", { class: "quiet" }, (title === item.name ? "" : item.name + ", ") + duration(item.seconds) + " this week")),
      choices(onpick, guess, true),
      guess ? el("p", { class: "quiet" }, "My guess is " + inline(byId(guess).label) + ", " + Math.round(item.confidence * 100) + "% sure"
        + (because ? " because of: " + because : "") + ".") : null,
      el("div", { class: "review-foot" },
        all ? el("label", { class: "switch-line", for: all.id }, all, el("span", null, "Use my answer for all of " + item.name)) : el("span"),
        el("span", { class: "quiet" }, "Stop whenever you like"),
        button("Skip", () => { state.skipped.add(targetKey(queueTarget(item))); renderTeach(); $("view-teach").querySelector("[data-focus=skip]")?.focus(); }, { data: { focus: "skip" } })));
  }

  function wordsSection() {
    const words = state.config?.studyKeywords || [];
    const input = el("input", { type: "text", class: "input", id: "new-word", placeholder: "calculus", autocomplete: "off" });
    const error = el("p", { class: "error", role: "alert", hidden: true });
    const add = button("Add word", null, { type: "submit" });
    return el("section", { class: "block" },
      el("h2", null, "Words that always mean focus"),
      el("p", { class: "quiet" }, "A window with one of these in its title counts as focus, whatever the app."),
      el("form", {
        class: "add-line", novalidate: true, onsubmit: (evt) => {
          evt.preventDefault();
          const word = input.value.trim();
          if (!word) { input.focus(); return; }
          busy(add, async () => {
            try {
              await saveConfig({ edit: { list: "studyKeywords", op: "add", item: word } });
              if ($("new-word")) $("new-word").value = "";
              renderTeach();
              $("new-word")?.focus();
              announce("Added " + word);
            } catch (err) {
              error.textContent = err.message;
              error.hidden = false;
            }
          });
        },
      }, el("label", { class: "sr-only", for: "new-word" }, "New word"), input, add),
      error,
      words.length ? el("ul", { class: "chips" }, words.map((word) => el("li", { class: "chip" }, el("span", { dir: "auto" }, word),
        el("button", {
          type: "button", class: "btn icon", "aria-label": "Remove " + word, onclick: (evt) => busy(evt.currentTarget, async () => {
            try {
              await saveConfig({ edit: { list: "studyKeywords", op: "delete", key: word, was: word } });
              renderTeach();
              $("new-word")?.focus();
              toast("Removed “" + word + "”", { undo: async () => { await saveConfig({ edit: { list: "studyKeywords", op: "add", item: word } }); renderTeach(); toast("Undone"); } });
            } catch (err) {
              toast(err.message, { error: true });
              loadSettings();
            }
          }),
        }, icon("close", 14))))) : null);
  }

  function labelledApps() {
    const apps = state.apps.filter((a) => a.label);
    return el("section", { class: "block" },
      el("h2", null, "Apps you labelled"),
      el("p", { class: "quiet" }, apps.length ? "Every window of these counts as what you chose." : "Label an app on Today and it stays here, where you can change it."),
      apps.length ? el("ul", { class: "pull" }, apps.map((a) => el("li", { class: "page" },
        el("span", { class: "page-title", title: a.app, dir: "auto" }, a.name),
        labelPill({ scope: "app", app: a.app, name: a.name, group: activityInfo(a.label)?.group || a.label, activity: a.label, taught: true })))) : null);
  }

  function learnedSection() {
    const ml = state.review.ml || {};
    const check = ml.selfCheck || {};
    const chips = (tokens, none) => (tokens?.length ? el("ul", { class: "chips" }, tokens.map((t) => el("li", { class: "chip", dir: "auto" }, t.token || t))) : el("p", { class: "quiet" }, none));
    const counts = state.activities.filter((a) => ml.activityCounts?.[a.id] > 0).map((a) => inline(a.label) + " " + ml.activityCounts[a.id]).join(", ");
    const app = el("input", { type: "text", class: "input", id: "try-app", list: "app-list", placeholder: "Any app", autocomplete: "off" });
    const title = el("input", { type: "text", class: "input", id: "try-title", placeholder: "Linear algebra, lecture 4", autocomplete: "off" });
    const result = el("div", { class: "try-result", role: "status" });
    const go = button("Try it", null, { type: "submit" });
    return el("section", { class: "block" },
      disclosure("What it has learned",
        el("dl", { class: "facts" },
          el("div", null, el("dt", null, "Labels from you"), el("dd", null, ml.totalExamples || 0), counts ? el("dd", { class: "quiet" }, counts) : null),
          el("div", null, el("dt", null, "Guesses them right"), el("dd", null, check.tested ? check.right + " of " + check.tested : "Not known yet"), check.tested ? el("dd", { class: "quiet" }, "with each one hidden in turn") : null),
          el("div", null, el("dt", null, "Built-in words"), el("dd", null, ml.knownWords || 0))),
        el("h3", null, "Strongest focus words"), chips(ml.topTokens?.work, "None yet."),
        el("h3", null, "Strongest chill words"), chips(ml.topTokens?.play, "None yet.")),
      disclosure("Try a title",
        el("p", { class: "quiet" }, "See what a window would count as. Nothing is saved."),
        el("datalist", { id: "app-list" }, state.apps.map((a) => el("option", { value: a.name }))),
        el("form", {
          class: "try", novalidate: true, onsubmit: (evt) => {
            evt.preventDefault();
            if (!app.value.trim() && !title.value.trim()) { title.focus(); return; }
            busy(go, async () => {
              const known = state.apps.find((a) => a.name.toLowerCase() === app.value.trim().toLowerCase());
              try {
                clear(result, verdict(await api("/api/ml/test", { app: known?.app || app.value.trim(), title: title.value.trim() })));
              } catch (err) {
                clear(result, el("p", { class: "error" }, err.message));
              }
            });
          },
        },
        el("label", { class: "field" }, el("span", null, "App"), app),
        el("label", { class: "field grow" }, el("span", null, "Window title"), title), go),
        result));
  }

  function verdict(d) {
    const info = labelInfo(d.group, d.activity);
    const sure = d.mlGroup ? groupInfo(d.mlGroup).label + ", " + Math.round(d.confidence * 100) + "% sure" + (d.because?.length ? " because of: " + d.because.join(", ") : "") + "." : "";
    const why = {
      keyword: "It has one of your focus words.", taught: "You labelled this window.", ml: "A guess: " + sure,
      rule: d.unsure ? "A matching rule says so, and the guess was not sure enough." : "The app or a matching rule says so.",
      privacy: "Private windows are not counted.", default: "Nothing matched, so it waits for you in Teach.",
    }[d.source] || "";
    return [
      el("p", null, swatch(info.color), el("strong", { dir: "auto" }, info.label), " ", el("span", { class: "quiet" }, categoryName(d.category))),
      el("p", { class: "quiet" }, why,
        sure && d.source !== "ml" && d.source !== "taught" ? " The guess was " + sure : "",
        d.activity && d.activityUnsure ? " It is not sure which kind of " + groupInfo(d.group).label.toLowerCase() + " this is." : ""),
    ];
  }

  // ---------- Settings ----------
  async function saveConfig(body) {
    const res = await api("/api/config", body);
    latest.config = (latest.config || 0) + 1; // An answer still on its way is from before this.
    $("view-settings").removeAttribute("aria-busy");
    takeConfig(res);
    syncSettings();
  }

  // Everything that shows a saved value again after it changed anywhere.
  const syncers = [];
  function syncSettings() {
    if (!state.config) return;
    showPower(state.config);
    showMark(markIn(state.config));
    for (const sync of syncers) sync(state.config);
    renderGuide();
  }

  // The words of the popup's switch, as in i18n/en.json.
  const POWER = { turnOff: "Turn everything off", turnOn: "Turn FocusGuard on" };

  // The main switch in the top bar. As for the daemon, only false is off.
  function showPower(cfg) {
    const node = $("power");
    const on = cfg.enabled !== false;
    node.checked = on;
    node.disabled = false;
    node.title = on ? POWER.turnOff : POWER.turnOn;
    $("off-line").hidden = on;
    document.body.classList.toggle("is-off", !on);
  }

  // The icon beside the name, and the one in the browser's tab, which the server picks.
  function showMark(name) {
    const node = $("brand-mark");
    if (node.dataset.icon === name) return;
    if (node.dataset.icon) $("favicon").setAttribute("href", "icon.svg?" + name); // A new address, or the browser keeps the old one.
    node.dataset.icon = name;
    clear(node, mark(name, 24));
  }

  const setPower = () => busy($("power"), async () => {
    const on = $("power").checked;
    try {
      await saveConfig({ changes: { enabled: on } });
      if (!on) announce($("off-line").textContent);
    } catch (err) {
      showPower(state.config); // What is saved, not what was pressed.
      toast(err.message, { error: true });
      loadSettings();
    }
  });

  // One setting: words on the left, its control on the right, and what became of the last change.
  function row(label, hint, control, id) {
    const status = el("span", { class: "status", "aria-live": "polite" });
    const error = el("p", { class: "error", role: "alert", hidden: true });
    const node = el("div", { class: "row" },
      el("div", { class: "row-text" }, el(id ? "label" : "span", { class: "row-label", for: id }, label), hint ? el("p", { class: "quiet" }, hint) : null, error),
      el("div", { class: "row-control" }, status, control));
    let timer = 0;
    node.fail = (text) => { error.textContent = text; error.hidden = !text; node.classList.toggle("bad", Boolean(text)); };
    node.save = async (work) => {
      window.clearTimeout(timer);
      node.fail("");
      status.className = "status";
      status.textContent = "Saving…";
      try {
        await work();
        status.className = "status done";
        clear(status, icon("check", 14), "Saved");
        timer = window.setTimeout(() => clear(status), 2500);
      } catch (err) {
        clear(status);
        syncSettings(); // Shows the saved value again, and may clear an old message.
        node.fail(err.message);
      }
    };
    return node;
  }

  // A setting that only refines the switch above it.
  function under(node) {
    node.classList.add("under");
    return node;
  }

  const read = (path) => (cfg) => path.split(".").reduce((v, key) => v?.[key], cfg);
  const change = (path, value) => ({ changes: path.split(".").reduceRight((v, key) => ({ [key]: v }), value) });

  let settingId = 0;
  function switchRow(path, label, hint, fallback, save) {
    const id = "set-" + ++settingId;
    const input = toggle({ id });
    const node = row(label, hint, input, id);
    input.addEventListener("change", () => node.save(() => (save ? save(input.checked) : saveConfig(change(path, input.checked)))));
    syncers.push((cfg) => { input.checked = read(path)(cfg) ?? fallback; });
    return node;
  }

  function numberRow(path, label, hint, fallback, opts, disabled) {
    const control = stepper({ ...opts, label });
    const node = row(label, hint, control);
    let timer = 0;
    const commit = () => {
      window.clearTimeout(timer);
      timer = 0;
      const wrong = control.problem();
      node.fail(wrong);
      const value = Number(control.input.value);
      if (wrong || value === (read(path)(state.config) ?? fallback)) return;
      node.save(() => saveConfig(change(path, value)));
    };
    control.input.addEventListener("change", commit);
    control.addEventListener("stepped", () => { window.clearTimeout(timer); timer = window.setTimeout(commit, 500); });
    syncers.push((cfg) => {
      // A press that is not saved yet, or a number being typed, stays.
      if (!timer && document.activeElement !== control.input) control.input.value = String(read(path)(cfg) ?? fallback);
      if (disabled) control.disable(disabled(cfg));
    });
    return node;
  }

  function selectRow(path, label, hint, fallback, options, text, disabled) {
    const id = "set-" + ++settingId;
    const input = select([], undefined, { id });
    const node = row(label, hint, input, id);
    input.addEventListener("change", () => node.save(() => saveConfig(change(path, Number(input.value)))));
    syncers.push((cfg) => {
      const value = Number(read(path)(cfg) ?? fallback);
      // A value set by hand in the file is shown too. 0 means never, so it goes last.
      const all = [...new Set([...options, value])].sort((a, b) => (a || Infinity) - (b || Infinity));
      clear(input, all.map((v) => el("option", { value: v }, text(v))));
      input.value = String(value);
      input.disabled = Boolean(disabled?.(cfg));
    });
    return node;
  }

  function choiceRow(path, label, hint, options, fallback, save) {
    const control = segmented(label, options, fallback, (value) => {
      control.set(value);
      node.save(() => saveConfig(change(path, value)));
    });
    const node = row(label, hint, control);
    syncers.push((cfg) => control.set(options.some(([v]) => v === read(path)(cfg)) ? read(path)(cfg) : fallback));
    return node;
  }

  const SECTIONS = [
    ["sessions", "Focus sessions", sessionsSettings],
    ["notifications", "Notifications", notificationSettings],
    ["sounds", "Sounds", soundSettings],
    ["icon", "Icon", iconSettings],
    ["labels", "Labels", labelSettings],
    ["limits", "Limits", limitSettings],
    ["bank", "Chill bank", bankSettings],
    ["tracking", "Tracking", trackingSettings],
    ["guessing", "Guessing", guessSettings],
    ["data", "Your data", dataSettings],
  ];

  function renderSettings() {
    const view = $("view-settings");
    if (!state.config) {
      clear(view, state.failed.config ? problem(state.failed.config.what, state.failed.config.err, loadSettings) : loading());
      return;
    }
    if (view.querySelector(".settings")) return; // Built once; syncSettings() keeps it current.
    syncers.length = 0;
    clear(view,
      el("header", { class: "view-head" }, el("div", null, el("h1", null, "Settings"), el("p", { class: "lead" }, "Changes save as you make them."))),
      el("div", { class: "settings" },
        el("nav", { class: "side", "aria-label": "Settings sections" }, SECTIONS.map(([id, name]) => el("a", { href: "#settings/" + id, data: { section: id } }, name))),
        el("div", null, SECTIONS.map(([id, name, build]) => el("section", { class: "group", id: "set-" + id, tabindex: -1, "aria-label": name }, el("h2", null, name), build())))));
    showSection();
  }

  // One section is on the page at a time. The others are only hidden, so a form left open keeps what is typed in it.
  function showSection() {
    for (const [id] of SECTIONS) if ($("set-" + id)) $("set-" + id).hidden = id !== state.section;
    markSide("settings", state.section);
  }

  // Shows in the list beside Settings or the Guide which part is open.
  function markSide(view, current) {
    for (const link of $("view-" + view).querySelectorAll(".side a")) {
      if (link.dataset.section !== current) {
        link.removeAttribute("aria-current");
        continue;
      }
      link.setAttribute("aria-current", "true");
      const side = link.parentNode; // One row that scrolls sideways in a narrow window.
      side.scrollLeft = link.offsetLeft - (side.clientWidth - link.offsetWidth) / 2;
    }
  }

  function sessionsSettings() {
    return [
      numberRow("coach.focusMinutes", "Focus for", "Pauses while you chill or are away.", 50, { min: 5, max: 240, step: 5, unit: "min" }),
      numberRow("coach.breakMinutes", "Then rest for", "", 10, { min: 1, max: 60, step: 5, unit: "min" }),
    ];
  }

  // The times a limit warns at, longest first, read like the daemon reads them.
  function warningTimes(cfg) {
    const raw = cfg.warningsMinutes;
    if (!Array.isArray(raw)) return [5, 1];
    const numbers = raw.filter((m) => typeof m === "number" && m <= 1440);
    const good = [...new Set(numbers.filter((m) => m > 0))].sort((a, b) => b - a);
    return good.length || numbers.length === raw.length ? good : [5, 1];
  }

  // Two rows, one setting: the second warning is always closer to the end than the first.
  function warningRows() {
    const times = [30, 15, 10, 5, 3, 2, 1];
    const text = (m) => plural(m, "minute");
    const make = (label, hint) => {
      const id = "set-" + ++settingId;
      const input = select([], undefined, { id });
      return [input, row(label, hint, input, id)];
    };
    const [first, firstRow] = make("First warning before a limit runs out", " ");
    const [second, secondRow] = make("Second warning", "");
    const more = firstRow.querySelector(".quiet");
    let dropped = 0; // The second warning that had to go when the first became the shortest there is.
    const fill = (input, options, value) => {
      const all = [...new Set([...options, value])].sort((a, b) => (b || -1) - (a || -1));
      clear(input, all.map((m) => el("option", { value: m }, m ? text(m) : input === first ? "None" : "Off")));
      input.value = String(value);
    };
    const save = (node) => node.save(() => saveConfig(change("warningsMinutes", [Number(first.value), Number(second.value)].filter(Boolean))));
    first.addEventListener("change", () => {
      const top = Number(first.value);
      const was = Number(second.value) || dropped;
      const next = was < top ? was : top > 1 ? 1 : 0;
      dropped = next ? 0 : was;
      fill(second, [...times.filter((m) => m < top), 0], next);
      save(firstRow);
    });
    second.addEventListener("change", () => save(secondRow));
    syncers.push((cfg) => {
      const [top = 0, next = 0, ...rest] = warningTimes(cfg);
      if (next || top !== 1) dropped = 0;
      fill(first, times, top);
      fill(second, [...times.filter((m) => m < top), 0], next);
      second.disabled = top <= 1 && !next;
      more.hidden = !rest.length;
      more.textContent = "Your config file also has " + rest.join(" and ") + " min. A change here removes " + (rest.length > 1 ? "those." : "that.");
    });
    return [firstRow, under(secondRow)];
  }

  function notificationSettings() {
    const off = (key) => (cfg) => cfg.coach?.[key] === false;
    return [
      el("h3", null, "Limits"),
      ...warningRows(),
      selectRow("limitRepeatMinutes", "When a limit is used up, remind me", "Only for limits that do not close the window.", 10, [5, 10, 15, 30, 60, 0],
        (m) => (m === 60 ? "Every hour" : m ? "Every " + m + " minutes" : "Once a day")),
      el("h3", null, "Focus reminders"),
      switchRow("coach.nudgeEnabled", "Remind me to do something useful", "", true),
      under(numberRow("coach.nudgeMinutes", "After this long without focus", "", 30, { min: 5, max: 240, step: 5, unit: "min" }, off("nudgeEnabled"))),
      switchRow("coach.standEnabled", "Remind me to get up", "", true),
      under(numberRow("coach.standMinutes", "After this long without a pause", "", 60, { min: 15, max: 240, step: 5, unit: "min" }, off("standEnabled"))),
      switchRow("coach.driftEnabled", "Remind me when I drift in a session", "", true),
      under(numberRow("coach.driftMinutes", "After this much chill", "", 2, { min: 1, max: 30, unit: "min" }, off("driftEnabled"))),
      under(numberRow("coach.driftAgainMinutes", "At most once every", "", 10, { min: 5, max: 60, step: 5, unit: "min" }, off("driftEnabled"))),
    ];
  }

  // In a group of radio buttons the arrow keys move, and choose what they reach.
  function radioKeys(group, pick) {
    group.addEventListener("keydown", (evt) => {
      const by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[evt.key];
      if (!by) return;
      evt.preventDefault();
      const all = [...group.children];
      const next = all[(all.indexOf(document.activeElement) + by + all.length) % all.length];
      next.focus();
      pick(next);
    });
  }

  function savedVolumes(cfg) {
    return Object.fromEntries(Object.entries(cfg.coach?.soundVolumes || {}).filter(([, o]) => Number.isFinite(o?.volume)));
  }

  function soundSettings() {
    const volume = el("input", { type: "range", class: "slider", min: 5, max: 100, step: 5, id: "volume" });
    const shown = el("output", { class: "num", for: "volume" });
    const volumeRow = row("Volume", " ", el("span", { class: "slider-line" }, volume, shown), "volume");
    const name = volumeRow.querySelector(".row-label");
    const hint = volumeRow.querySelector(".quiet");
    const syncVolume = () => {
      const saved = savedVolumes(state.config);
      const output = state.sounds?.output;
      const value = (output && saved[output.id]?.volume) ?? state.config.coach?.soundVolume ?? 60;
      if (!volume.matches(":active")) volume.value = String(value);
      volume.disabled = state.config.coach?.soundEnabled === false;
      shown.textContent = volume.value + "%";
      name.textContent = output ? "Volume on " + output.name : "Volume";
      const others = Object.entries(saved).filter(([id]) => id !== output?.id).map(([, o]) => o.name + " " + o.volume + "%");
      hint.textContent = "Speakers and headphones each keep their own." + (others.length ? " Also saved: " + others.join(", ") + "." : "");
    };
    // Headphones may have been plugged in or out since the page was drawn.
    const checkOutput = async () => {
      if (!state.sounds || volume.matches(":active")) return;
      const { output } = await api("/api/sounds");
      if (output?.id === state.sounds.output?.id) return;
      state.sounds.output = output;
      syncVolume();
    };
    volume.addEventListener("input", () => { shown.textContent = volume.value + "%"; });
    volume.addEventListener("change", () => volumeRow.save(async () => {
      const value = Number(volume.value);
      const sounds = await api("/api/sounds").catch(() => state.sounds);
      const output = sounds?.output;
      if (state.sounds) state.sounds.output = output;
      await saveConfig({ changes: { coach: output ? { soundVolumes: { [output.id]: { name: output.name, volume: value } } } : { soundVolume: value } } });
    }));

    const cards = el("div", { class: "profiles", role: "radiogroup", "aria-label": "Sound style" });
    const profileRow = row("Sound style", "", null);
    profileRow.classList.add("stacked");
    profileRow.appendChild(cards);
    const tests = el("div", { class: "choices" });
    const testRow = row("Hear a sound", "Do Not Disturb keeps reminders quiet, but not these.", null);
    testRow.classList.add("stacked");
    testRow.appendChild(tests);
    const files = el("code");
    const activeProfile = () => cards.querySelector("[aria-checked=true]")?.dataset.profile || "gentle";

    syncers.push((cfg) => {
      syncVolume();
      const profiles = state.sounds?.profiles || [];
      const saved = cfg.coach?.soundProfile || "gentle";
      const known = profiles.some((p) => p.id === saved);
      const active = known ? saved : "gentle";
      const focused = cards.contains(document.activeElement);
      clear(cards, profiles.map((p) => el("button", {
        type: "button", role: "radio", "aria-checked": String(p.id === active), tabindex: p.id === active ? 0 : -1, data: { profile: p.id },
        onclick: () => pick(p.id),
      }, el("strong", null, p.name || p.id), el("span", null, p.description || (p.custom ? "Your own sounds" : "")))));
      if (focused) cards.querySelector("[aria-checked=true]")?.focus();
      profileRow.fail(state.sounds && !known ? "The sound style “" + saved + "” was not found, so the gentle sounds play." : "");
      const events = Object.entries(state.sounds?.events || {});
      if (tests.children.length !== events.length) {
        clear(tests, events.map(([id, label]) => {
          const b = el("button", {
            type: "button", class: "choice", onclick: () => busy(b, async () => {
              testRow.fail("");
              try {
                await checkOutput();
                const res = await api("/api/sound", { name: id, volume: Number(volume.value), profile: activeProfile() });
                if (!res.ok) testRow.fail("No sound player was found (pw-play or paplay).");
              } catch (err) {
                testRow.fail(err.message);
              }
            }),
          }, icon("play", 14), label);
          return b;
        }));
      }
      files.textContent = events.map(([id]) => id).join(", ");
    });
    const pick = (id) => {
      if (id === activeProfile()) return;
      cards.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.profile === id)));
      profileRow.save(() => saveConfig(change("coach.soundProfile", id)));
    };
    radioKeys(cards, (card) => pick(card.dataset.profile));
    const area = el("div", { onfocusin: () => checkOutput().catch(() => {}), onpointerenter: () => checkOutput().catch(() => {}) },
      switchRow("coach.soundEnabled", "Play a sound with each reminder", "", true),
      volumeRow, profileRow, testRow,
      disclosure("Add your own sounds",
        el("p", null, "Make a folder ", el("code", null, "~/.config/focusguard/sounds/<name>/"), " and put WAV, OGG, or FLAC files in it with these names: ", files,
          ". A missing one plays the gentle sound. Then press Refresh at the top.")));
    return area;
  }

  // ---------- Labels ----------
  function labelSettings() {
    const groups = el("div", { class: "label-groups" });
    const gone = el("div");
    let open = null; // The one form that is open: which one, and its node with whatever is typed in it.
    let drawn = "";

    const find = (key) => [...groups.querySelectorAll("[data-focus]"), ...gone.querySelectorAll("[data-focus]")].find((n) => n.dataset.focus === key);
    const draw = (...keys) => {
      const active = document.activeElement;
      const had = groups.contains(active) || gone.contains(active);
      if (had && !keys.length) keys = [active.dataset.focus];
      clear(groups, ["work", "play", "neutral"].map(groupBlock));
      const list = gone.querySelector("details")?.open;
      clear(gone, state.removed.length ? disclosure("Removed", el("ul", { class: "plain-list" }, state.removed.map(goneRow))) : null);
      if (list && state.removed.length) gone.querySelector("details").open = true;
      const next = had && active.isConnected ? active : keys.map(find).find(Boolean);
      if (next) next.focus({ preventScroll: true });
      else if (keys.length && !$("set-labels").hidden) $("set-labels").focus({ preventScroll: true });
    };
    syncers.push(() => {
      const now = JSON.stringify([state.groups, state.activities, state.removed, state.labelRules]);
      if (now === drawn) return; // Nothing new, so nothing moves under the pointer or the keyboard.
      drawn = now;
      if (open?.id && !activityInfo(open.id)) open = null;
      draw();
    });

    const start = (kind, id, node) => {
      open = { kind, id, node };
      draw();
      node.querySelector("input, select").focus();
      node.scrollIntoView({ block: "nearest" });
    };
    const stop = (...keys) => { open = null; draw(...keys); };

    // Saves one change, then shows it everywhere. Undo is another one.
    const save = async (edit) => {
      const res = await api("/api/config", { edit: { list: "activities", ...edit } });
      await loadLabels();
      takeConfig(res);
      return res;
    };
    const everywhere = () => {
      syncSettings();
      return Promise.all([loadDay(), loadReview(), state.trends ? loadTrends() : null, loadSettings()]);
    };
    const undo = (edit) => async () => {
      try {
        await save(edit);
        everywhere();
        toast("Undone");
        if (document.activeElement === document.body) (find("rename " + edit.key) || $("main")).focus({ preventScroll: true });
      } catch (err) {
        toast(err.message, { error: true });
      }
    };

    // Every form here: what it asks, one button that does it, and what the server said if it could not.
    const form = (label, fields, action, kind, back, work) => {
      const error = el("p", { class: "error", role: "alert", hidden: true });
      const go = button(action, null, { kind, type: "submit" });
      return el("form", {
        class: "label-form", novalidate: true, "aria-label": label,
        onkeydown: (evt) => { if (evt.key === "Escape") { evt.stopPropagation(); stop(back); } },
        onsubmit: (evt) => {
          evt.preventDefault();
          busy(go, async () => {
            error.hidden = true;
            try {
              await work();
              everywhere();
            } catch (err) {
              error.textContent = err.message;
              error.hidden = false;
              go.form?.scrollIntoView({ block: "nearest" });
            }
          });
        },
      }, fields, error, el("div", { class: "form-foot" }, go, button("Cancel", () => stop(back))));
    };

    const nameInput = (value, label) => el("input", { type: "text", class: "input", value, dir: "auto", autocomplete: "off", spellcheck: "false", "aria-label": label });
    const nameIn = (input, mayBeEmpty) => {
      const name = input.value.trim();
      const most = state.labelRules.maxName || 18;
      const wrong = !name && !mayBeEmpty ? "Type a name." : [...name].length > most ? "Use at most " + most + " letters." : "";
      if (!wrong) return name;
      input.focus();
      throw new Error(wrong);
    };

    const addForm = (group) => {
      const input = nameInput("", "Name of the new label");
      return form("New label in " + group.label, input, "Add", "primary", "add " + group.id, async () => {
        const name = nameIn(input);
        await save({ op: "add", item: { label: name, group: group.id } });
        stop("add " + group.id);
        toast("Added " + inline(name));
      });
    };

    const renameForm = (a) => {
      const input = nameInput(a.label, "New name for " + a.label);
      const first = a.builtin && a.renamed;
      return form("Rename " + a.label, [input, first ? el("p", { class: "quiet" }, "Leave it empty to get the original name back.") : null], "Save", "primary", "rename " + a.id, async () => {
        const name = nameIn(input, first);
        if (name !== a.label) {
          await save({ op: "rename", key: a.id, label: name });
          toast("Renamed to " + inline(activityInfo(a.id)?.label || name), { undo: undo({ op: "rename", key: a.id, label: a.builtin && !a.renamed ? "" : a.label }) });
        }
        stop("rename " + a.id);
      });
    };

    const removeForm = (a) => {
      const others = () => inGroup(a.group).filter((o) => o.id !== a.id);
      const nowhere = groupInfo("neutral").label;
      const options = () => [...(a.group === "neutral" ? [["", nowhere]] : []), ...others().map((o) => [o.id, o.label])];
      // The last label a group came with is its most general one.
      const into = labelSelect(options, a.group === "neutral" ? "" : (others().filter((o) => o.builtin).pop() || others()[0])?.id);
      const warning = el("p", { hidden: true });
      const warn = () => {
        const closing = entries(state.config, "limits").filter((r) => r.enabled !== false && r.matchType === "group" && into.value && covers(r.pattern, into.value) && closesWindows(r, state.config));
        warning.hidden = !closing.length;
        warning.textContent = "This time will also count toward " + closing.map((r) => "“" + inline(r.name || "a limit") + "”").join(" and ") + ", which can close windows.";
      };
      into.addEventListener("change", warn);
      warn();
      return form("Remove " + a.label, [field("Count its time as", into), warning], "Remove", "danger", "remove " + a.id, async () => {
        await save({ op: "remove", key: a.id, into: into.value || null });
        stop("add " + a.group);
        toast("Removed " + inline(a.label), { undo: undo({ op: "restore", key: a.id }) });
      });
    };

    const iconButton = (name, title, key, onclick) => el("button", { type: "button", class: "btn icon", title, "aria-label": title, data: { focus: key }, onclick }, icon(name));

    const labelRow = (a, i, all) => {
      const form = open?.id === a.id ? open : null;
      if (form?.kind === "rename") return el("li", null, form.node); // The field stands where the name was.
      return el("li", null, el("div", { class: "label-line" }, swatch(a.color), el("span", { class: "grow", dir: "auto" }, a.label), form ? null : [
        iconButton("pencil", "Rename " + inline(a.label), "rename " + a.id, () => start("rename", a.id, renameForm(a))),
        a.group !== "neutral" && all.length === 1 ? null : iconButton("close", "Remove " + inline(a.label), "remove " + a.id, () => start("remove", a.id, removeForm(a))),
      ]), form?.node);
    };

    const groupBlock = (id) => {
      const group = groupInfo(id);
      const labels = inGroup(id);
      const most = state.labelRules.maxPerGroup || 6;
      return el("section", { "aria-label": group.label }, el("h3", null, group.label),
        labels.length ? el("ul", null, labels.map(labelRow)) : null,
        labels.length === 1 && id !== "neutral" ? el("p", { class: "quiet" }, group.label + " always keeps one label.") : null,
        open?.kind === "add " + id ? open.node
          : labels.length >= most ? el("p", { class: "quiet" }, "At most " + most + " labels here.")
            : button([icon("plus"), "Add a label"], () => start("add " + id, "", addForm(group)), { kind: "bare", data: { focus: "add " + id }, "aria-label": "Add a label to " + group.label }));
    };

    const goneRow = (a) => {
      const back = button("Put back", () => busy(back, async () => {
        try {
          await save({ op: "restore", key: a.id });
          everywhere();
          (find("rename " + a.id) || $("set-labels")).focus({ preventScroll: true });
          toast(inline(a.label) + " is back");
        } catch (err) {
          toast(err.message, { error: true });
        }
      }), { data: { focus: "restore " + a.id }, "aria-label": "Put back " + a.label });
      const now = byId(countedAs(a.id));
      return el("li", null, swatch(groupInfo(a.group).color), el("span", { class: "grow" }, el("span", { dir: "auto" }, a.label), " ",
        el("span", { class: "quiet" }, now.id === "neutral" ? "now not counted" : ["now counts as ", inline(now.label)])), back);
    };

    return [el("p", { class: "quiet section-note" }, "The names for what you do. Change them as you like, your past time is kept."), groups, gone];
  }

  // ---------- Limits ----------
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const escapeRegex = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // The plain text behind a pattern like ^Chill > Video$, or null if it says more than that.
  function plainPattern(pattern, whole) {
    const p = String(pattern || "").replace(/^\(\?i\)/, "");
    const inner = whole ? (/^\^(.*)\$$/s.exec(p) || [])[1] : p;
    if (!inner) return null;
    const text = inner.replace(/\\([.*+?^${}()|[\]\\ -])/g, "$1");
    return escapeRegex(text) === inner.replace(/\\([ -])/g, "$1") ? text : null;
  }

  function groupId(pattern) {
    const word = String(pattern || "").trim().replace(/^\^|\$$/g, "").toLowerCase();
    const old = { focus: "work", work: "work", productivity: "work", chill: "play", leisure: "play", play: "play", neutral: "neutral" };
    const known = state.activities.find((a) => a.id === word || a.aliases?.includes(word));
    return known ? known.id : old[word] || null;
  }

  // Whether a limit on this pattern counts this label. Hand-written ones may name several.
  function covers(pattern, id) {
    const one = groupId(pattern);
    if (one) return one === id;
    try {
      return new RegExp(pattern, "i").test(id);
    } catch {
      return false;
    }
  }

  // What a rule is about, in terms of the form: a kind and a plain value.
  function ruleTarget(rule) {
    const type = rule.matchType || "category";
    if (type === "group") {
      const id = groupId(rule.pattern);
      if (id) return { kind: "group", value: id, text: byId(id).label };
    } else {
      const plain = plainPattern(rule.pattern, type !== "title");
      if (plain !== null) {
        const app = type === "app" ? state.apps.find((a) => a.app.toLowerCase() === plain.toLowerCase()) : null;
        return { kind: type, value: app?.app || plain, text: type === "app" ? app?.name || plain : type === "category" ? categoryName(plain) : "Titles with “" + plain + "”" };
      }
    }
    return { kind: "pattern", type, value: rule.pattern || "", text: "Windows that match a pattern" };
  }

  function scheduleText(schedule) {
    if (!schedule) return "";
    const days = [...new Set(daysOf(schedule))].sort();
    const key = days.join("");
    const when = key === "1234567" ? "every day" : key === "12345" ? "on weekdays" : key === "67" ? "on weekends" : "on " + days.map((d) => DAYS[d - 1]).join(", ");
    return schedule.start && schedule.end ? when + " from " + schedule.start + " to " + schedule.end : when;
  }

  const closesWindows = (rule, cfg) => rule.mode !== "remind" && rule.action === "close" && cfg.enforcementMode !== "remind";

  function ruleSentence(rule, cfg) {
    if (state.skippedLimits.includes(cfg.limits.indexOf(rule))) return "Has a mistake, so it is not in use. Edit it to fix it.";
    const end = closesWindows(rule, cfg) ? "the window closes" : "you get a reminder";
    const when = scheduleText(rule.schedule);
    const words = rule.mode === "block"
      ? "Not allowed" + (when ? " " + when : " at any time") + ": " + end + "."
      : (Number(rule.dailyMinutes) > 0 ? minutes(rule.dailyMinutes) + " a day" : rule.usePlayBank ? "As long as the chill bank lasts" : "No time at all")
        + (when ? ", counted " + when : "") + ", then " + end + "."
        + (rule.usePlayBank && Number(rule.dailyMinutes) > 0 ? " Ends sooner if the chill bank is empty." : "");
    return words;
  }

  function limitSettings() {
    const list = el("ul", { class: "rules" });
    const adding = el("div");
    let editing = null;
    let openForm = null;
    const addBtn = button([icon("plus"), "Add a limit"], () => {
      clear(adding, ruleForm(null, () => { clear(adding); addBtn.hidden = false; addBtn.focus(); }));
      addBtn.hidden = true;
      adding.querySelector("select").focus();
    });
    const draw = (cfg) => {
      const rules = entries(cfg, "limits");
      clear(list, rules.map((rule) => {
        const key = rule.id || rule.name || "";
        const name = rule.name || key || "Limit";
        if (editing === key) {
          const done = () => { editing = openForm = null; draw(state.config); [...list.querySelectorAll("[data-edit]")].find((b) => b.dataset.edit === key)?.focus(); };
          return (openForm ||= el("li", { class: "rule editing" }, ruleForm(rule, done))); // Keeps what is typed in it.
        }
        const on = toggle({ "aria-label": name });
        on.checked = rule.enabled !== false;
        on.addEventListener("change", async () => {
          try {
            await saveConfig({ edit: { list: "limits", op: "update", key, was: rule, set: { enabled: on.checked } } });
            announce(name + (on.checked ? " on" : " off"));
            [...list.querySelectorAll("input")].find((i) => i.getAttribute("aria-label") === name)?.focus();
          } catch (err) {
            toast(err.message, { error: true });
            loadSettings();
          }
        });
        return el("li", { class: "rule" + (on.checked ? "" : " off") }, on,
          el("div", { class: "grow" }, el("strong", { dir: "auto" }, name), el("p", null, el("span", { class: "rule-what", dir: "auto" }, ruleTarget(rule).text), " ", ruleSentence(rule, cfg))),
          button("Edit", () => { editing = key; openForm = null; draw(state.config); list.querySelector(".editing select")?.focus(); }, { data: { edit: key }, "aria-label": "Edit " + name }));
      }));
      if (!rules.length) list.appendChild(el("li", { class: "quiet" }, "No limits yet."));
    };
    syncers.push((cfg) => {
      if (editing !== null && list.querySelector(".editing")?.contains(document.activeElement)) return;
      draw(cfg);
    });
    return [
      choiceRow("enforcementMode", "When a limit runs out", "“Only remind me” never closes a window, whatever a limit says.", [["enforce", "Follow each limit"], ["remind", "Only remind me"]], "enforce"),
      list, adding, el("div", { class: "actions" }, addBtn),
    ];
  }

  const field = (label, control, hint) => el("label", { class: "field" }, el("span", null, label), control, hint ? el("small", { class: "quiet" }, hint) : null);
  const countsAs = (withGroups) => ["work", "play", "neutral"].map((g) => ({
    label: groupInfo(g).label,
    options: [[withGroups === "rule" && g !== "neutral" ? { work: "focus", play: "chill" }[g] : g, g === "neutral" ? groupInfo(g).label : (withGroups === "rule" ? "All " + groupInfo(g).label.toLowerCase() : groupInfo(g).label + ", kind decided by the title")],
      ...inGroup(g).map((a) => [a.id, a.label])],
  }));

  // A list of labels that keeps up when they change, even in a form that is open.
  function labelSelect(options, value) {
    const node = select(options(), value, { "data-labels": true });
    node.refill = () => {
      const was = node.value;
      node.replaceChildren(...select(options()).childNodes);
      node.value = was;
      if (node.selectedIndex < 0) node.value = countedAs(was);
      if (node.selectedIndex < 0) node.selectedIndex = 0;
    };
    return node;
  }

  // "8:00" works in the file, but a time field only takes "08:00".
  const timeValue = (text) => (/^\d:\d\d$/.test(text || "") ? "0" + text : text || "");

  function ruleForm(rule, done) {
    const start = rule ? ruleTarget(rule) : { kind: "group", value: inGroup("play")[0]?.id || "play" };
    const blocked = rule?.mode === "block";
    const oldName = rule ? start.text + " limit" : ""; // Named after its target, so it follows it.
    const closes = rule ? rule.mode !== "remind" && rule.action === "close" : false;
    const groupValue = (id) => ({ work: "focus", play: "chill" })[id] || id;

    const kind = select([["group", "A group or label"], ["app", "An app"], ["category", "A category"], ["title", "Words in the title"], ["pattern", "A pattern (advanced)"]], start.kind);
    const group = labelSelect(() => countsAs("rule"), start.kind === "group" ? groupValue(start.value) : undefined);
    const apps = state.apps.map((a) => [a.app, a.name]);
    if (start.kind === "app" && !apps.some(([a]) => a === start.value)) apps.unshift([start.value, start.value]);
    const app = select(apps, start.kind === "app" ? start.value : undefined);
    const names = [...new Set([...entries(state.config, "categories").filter((c) => !String(c.id || "").startsWith("app-label:")).map((c) => c.name), "Uncategorized", ...(start.kind === "category" ? [start.value] : [])])];
    const category = select(names.map((n) => [n, categoryName(n)]), start.kind === "category" ? start.value : undefined);
    const title = el("input", { type: "text", class: "input", value: start.kind === "title" ? start.value : "", placeholder: "youtube", autocomplete: "off" });
    const patternType = select([["app", "App id"], ["title", "Window title"], ["category", "Category name"], ["group", "Group name"]], start.type || "app");
    const pattern = el("input", { type: "text", class: "input code", value: start.kind === "pattern" ? start.value : "", placeholder: "^(steam|lutris)$", autocomplete: "off", spellcheck: "false" });

    const targets = {
      group: field("Which one", group), app: field("Which app", app), category: field("Which category", category), title: field("Words", title),
      pattern: el("div", { class: "form-line" }, field("Match against", patternType), field("Pattern", pattern, "A regular expression. Capital letters do not matter.")),
    };
    const type = segmented("Kind of limit", [["timer", "Time per day"], ["block", "Not allowed"]], blocked ? "block" : "timer", (v) => { type.set(v); sync(); });
    const mins = stepper({ min: 0, max: 1440, step: 5, unit: "min a day", label: "Minutes a day" });
    mins.input.value = String(rule?.dailyMinutes ?? 30);
    const bank = toggle({});
    bank.checked = Boolean(rule?.usePlayBank);
    const outcome = segmented("Then", [["notify", "Remind me"], ["close", "Close the window"]], closes ? "close" : "notify", (v) => outcome.set(v));
    const timed = toggle({});
    timed.checked = Boolean(rule?.schedule);
    const chosen = new Set(daysOf(rule?.schedule));
    const days = el("div", { class: "days", role: "group", "aria-label": "Days" }, DAYS.map((d, i) => el("button", {
      type: "button", "aria-pressed": String(chosen.has(i + 1)), onclick: (evt) => {
        if (chosen.has(i + 1)) chosen.delete(i + 1);
        else chosen.add(i + 1);
        evt.currentTarget.setAttribute("aria-pressed", String(chosen.has(i + 1)));
      },
    }, d)));
    const from = el("input", { type: "time", class: "input", value: timeValue(rule?.schedule?.start) });
    const until = el("input", { type: "time", class: "input", value: timeValue(rule?.schedule?.end) });
    const name = el("input", { type: "text", class: "input", value: rule?.name || "", placeholder: "Chosen for you if empty", autocomplete: "off", maxlength: 80 });
    const error = el("p", { class: "error", role: "alert", hidden: true });

    const minsField = el("div", { class: "field" }, el("span", null, "Allow"), mins);
    const bankLine = el("label", { class: "switch-line" }, bank, el("span", null, "End sooner if the chill bank is empty"));
    const when = el("div", { class: "form-line" }, el("div", { class: "field" }, el("span", null, "Days"), days), field("From", from), field("Until", until));
    const sync = () => {
      for (const [id, node] of Object.entries(targets)) node.hidden = id !== kind.value;
      const block = type.value() === "block";
      minsField.hidden = bankLine.hidden = block;
      when.hidden = !timed.checked;
    };
    kind.addEventListener("change", sync);
    timed.addEventListener("change", sync);
    sync();

    const collect = () => {
      const k = kind.value;
      const text = title.value.trim();
      if (k === "title" && !text) throw new Error("Type the words to look for in the title.");
      if (k === "pattern" && !pattern.value.trim()) throw new Error("Type a pattern.");
      const target = {
        group: { matchType: "group", pattern: group.value }, app: { matchType: "app", pattern: "^" + escapeRegex(app.value) + "$" },
        category: { matchType: "category", pattern: "^" + escapeRegex(category.value) + "$" }, title: { matchType: "title", pattern: escapeRegex(text) },
        pattern: { matchType: patternType.value, pattern: pattern.value.trim() },
      }[k];
      const block = type.value() === "block";
      if (!block && mins.problem()) throw new Error(mins.problem());
      if (timed.checked && !chosen.size) throw new Error("Choose at least one day.");
      if (timed.checked && Boolean(from.value) !== Boolean(until.value)) throw new Error("Give both times, or leave both empty for the whole day.");
      const what = { group: () => byId(groupId(group.value)).label, app: () => app.selectedOptions[0].text, category: () => category.selectedOptions[0].text, title: () => text, pattern: () => "Pattern" }[k]();
      const same = rule && block === blocked && (outcome.value() === "close") === closes;
      return {
        name: name.value.trim() && name.value.trim() !== oldName ? name.value.trim() : what + " limit",
        // An untouched target keeps its exact old pattern.
        ...(rule && k === start.kind && k !== "pattern" && ruleTarget({ ...target }).value === start.value ? { matchType: rule.matchType || "category", pattern: rule.pattern } : target),
        mode: same ? rule.mode : block ? "block" : outcome.value() === "close" ? "timer" : "remind",
        action: same ? rule.action : outcome.value(),
        dailyMinutes: block ? Number(rule?.dailyMinutes) || 0 : Number(mins.input.value),
        usePlayBank: bank.checked,
        schedule: timed.checked ? { days: [...chosen].sort(), start: from.value || null, end: until.value || null } : null,
      };
    };
    const save = button("Save limit", null, { kind: "primary", type: "submit" });
    const form = el("form", {
      class: "form", novalidate: true, "aria-label": rule ? "Edit " + rule.name : "New limit",
      onsubmit: (evt) => {
        evt.preventDefault();
        busy(save, async () => {
          error.hidden = true;
          try {
            const next = collect();
            if (rule) {
              const set = Object.fromEntries(Object.entries(next).filter(([key, v]) => JSON.stringify(v) !== JSON.stringify(rule[key] ?? (key === "schedule" ? null : undefined))));
              if (Object.keys(set).length) await saveConfig({ edit: { list: "limits", op: "update", key: rule.id || rule.name || "", was: rule, set } });
            } else {
              const slug = next.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "limit";
              await saveConfig({ edit: { list: "limits", op: "add", item: { id: slug + "-" + Date.now().toString(36).slice(-4), enabled: true, ...next } } });
            }
            done();
            toast("Saved " + next.name);
          } catch (err) {
            error.textContent = err.message;
            error.hidden = false;
          }
        });
      },
      onkeydown: (evt) => { if (evt.key === "Escape") { evt.stopPropagation(); done(); } },
    },
    el("div", { class: "form-line" }, field("Limit", kind), Object.values(targets)),
    el("div", { class: "form-line" }, el("div", { class: "field" }, el("span", null, "How"), type), minsField, el("div", { class: "field" }, el("span", null, "Then"), outcome)),
    bankLine,
    el("label", { class: "switch-line" }, timed, el("span", null, "Only on some days or hours")), when,
    field("Name", name), error,
    el("div", { class: "form-foot" }, save, button("Cancel", done),
      rule ? confirmButton("Delete limit", "Delete it?", async () => {
        try {
          await saveConfig({ edit: { list: "limits", op: "delete", key: rule.id || rule.name || "", was: rule } });
          done();
          const back = () => saveConfig({ edit: { list: "limits", op: "add", item: rule } }).then(() => toast("Undone"));
          toast("Deleted " + (rule.name || "the limit"), { undo: rule.id ? back : null });
        } catch (err) {
          error.textContent = err.message;
          error.hidden = false;
        }
      }) : null));
    return form;
  }

  // ---------- Chill bank, tracking, guessing ----------
  function bankSettings() {
    const off = (cfg) => cfg.playBank?.enabled === false;
    const ratio = el("div", null,
      numberRow("playBank.earnMinutesPerWorkHour", "One hour of focus earns", "", 20, { min: 0, max: 120, step: 5, unit: "min" }, off),
      numberRow("playBank.dailyBasePlayMinutes", "Every day starts with", "", 15, { min: 0, max: 480, step: 5, unit: "min" }, off),
      numberRow("playBank.dailyMaxPlayMinutes", "Never more in a day than", "", 120, { min: 0, max: 720, step: 15, unit: "min" }, off));
    const fixed = el("div", null, numberRow("playBank.fixedDailyPlayMinutes", "Chill time every day", "", 60, { min: 0, max: 720, step: 15, unit: "min" }, off));
    syncers.push((cfg) => {
      fixed.hidden = cfg.playBank?.mode !== "fixed";
      ratio.hidden = !fixed.hidden;
    });
    return [
      switchRow("playBank.enabled", "Use a chill bank", "Chill time you can spend each day. Limits can follow it.", true),
      choiceRow("playBank.mode", "Where it comes from", "", [["ratio", "Earned by focusing"], ["fixed", "Same every day"]], "ratio"),
      ratio, fixed,
    ];
  }

  function trackingSettings() {
    const time = (s) => (s < 60 ? s + " seconds" : s % 60 ? duration(s) + " " + (s % 60) + "s" : plural(s / 60, "minute"));
    const watch = (m) => (m === 0 ? "No limit" : m < 60 ? m + " minutes" : m % 60 ? minutes(m) : plural(m / 60, "hour"));
    return [
      selectRow("afkTimeoutSeconds", "Count me as away after", "Time without touching the keyboard or mouse.", 180, [60, 120, 180, 300, 600, 900, 1800], time),
      switchRow("presence.detectWatching", "Notice when I am watching", "A playing video or a call counts as being here, even with no typing.", true),
      under(selectRow("presence.maxWatchMinutes", "For at most", "Longer than this without input and you count as away.", 120, [30, 60, 90, 120, 180, 240, 0], watch, (cfg) => cfg.presence?.detectWatching === false)),
      numberRow("minDwellSeconds", "Ignore windows I only pass", "Anything open for less time is not recorded.", 4, { min: 0, max: 60, unit: "sec" }),
      switchRow("privacy.redactPrivateWindows", "Hide titles of private windows", "They are saved as “Private Window” and never learned from.", true),
    ];
  }

  function guessSettings() {
    const saveMl = async (body) => {
      const res = await api("/api/ml/settings", body);
      state.config = { ...state.config, ml: res.ml };
      syncSettings();
      renderTeach();
    };
    const slider = el("input", { type: "range", class: "slider", min: 50, max: 95, step: 1, id: "sure" });
    const shown = el("output", { class: "num", for: "sure" });
    const sureRow = row("How sure a guess must be", "Lower guesses more. Higher asks you more in Teach.", el("span", { class: "slider-line" }, slider, shown), "sure");
    slider.addEventListener("input", () => { shown.textContent = slider.value + "%"; });
    slider.addEventListener("change", () => sureRow.save(() => saveMl({ confidenceThreshold: Number(slider.value) / 100 })));
    syncers.push((cfg) => {
      slider.value = String(Math.round((cfg.ml?.confidenceThreshold ?? 0.72) * 100));
      slider.disabled = cfg.ml?.enabled === false;
      shown.textContent = slider.value + "%";
    });
    return [
      switchRow("ml.enabled", "Guess what each window is", "Learns from your labels. Runs only on this computer.", true, (on) => saveMl({ enabled: on })),
      sureRow, disclosure("Matching rules (advanced)", categoryList()),
    ];
  }

  function categoryList() {
    const list = el("ul", { class: "rules" });
    const adding = el("div");
    let editing = null;
    let openForm = null;
    const keyOf = (c) => JSON.stringify([c.id, c.name, c.appRegex, c.titleRegex]);
    const addBtn = button([icon("plus"), "Add a rule"], () => {
      clear(adding, categoryForm(null, () => { clear(adding); addBtn.hidden = false; addBtn.focus(); }));
      addBtn.hidden = true;
      adding.querySelector("input").focus();
    });
    const draw = (cfg) => {
      const items = entries(cfg, "categories").filter((c) => !String(c.id || "").startsWith("app-label:")).sort((a, b) => Number(b.priority || 0) - Number(a.priority || 0));
      clear(list, items.map((c) => {
        const key = keyOf(c);
        if (editing === key) {
          return (openForm ||= el("li", { class: "rule editing" }, categoryForm(c, () => { editing = openForm = null; draw(state.config); [...list.querySelectorAll("[data-edit]")].find((b) => b.dataset.edit === key)?.focus(); })));
        }
        const line = (label, text) => (text ? el("p", { class: "pattern" }, label + " ", el("code", { title: text }, text)) : null);
        return el("li", { class: "rule" }, swatch(labelInfo(groupId(c.group) || "neutral", c.activity && groupId(c.activity)).color),
          el("div", { class: "grow" }, el("strong", { dir: "auto" }, categoryName(c.name)),
            el("p", null, groupInfo(groupId(c.group)).label + (c.activity ? ", " + inline(byId(groupId(c.activity)).label) : "") + ". Priority " + (c.priority ?? 0) + (c.ambiguous ? ". Only a hint" : "")),
            line("App", c.appRegex), line("Title", c.titleRegex)),
          button("Edit", () => { editing = key; openForm = null; draw(state.config); list.querySelector(".editing input")?.focus(); }, { data: { edit: key }, "aria-label": "Edit " + categoryName(c.name) }));
      }));
      if (!items.length) list.appendChild(el("li", { class: "quiet" }, "No rules. FocusGuard only guesses."));
    };
    syncers.push((cfg) => {
      if (editing !== null && list.querySelector(".editing")?.contains(document.activeElement)) return;
      draw(cfg);
    });
    return [el("p", { class: "quiet" }, "Patterns that sort windows before any guess. The highest priority wins, and your own labels beat them all."), list, adding, el("div", { class: "actions" }, addBtn)];
  }

  function categoryForm(cat, done) {
    const name = el("input", { type: "text", class: "input", value: cat?.name || "", placeholder: "Focus > Design", autocomplete: "off", maxlength: 80 });
    const as = labelSelect(() => countsAs("category"), cat ? (cat.activity && groupId(cat.activity)) || groupId(cat.group) || "neutral" : "work");
    const priority = stepper({ min: 0, max: 999, step: 5, label: "Priority" });
    priority.input.value = String(cat?.priority ?? 85);
    const appRe = el("input", { type: "text", class: "input code", value: cat?.appRegex || "", placeholder: "(?i)^(figma|blender)$", autocomplete: "off", spellcheck: "false" });
    const titleRe = el("input", { type: "text", class: "input code", value: cat?.titleRegex || "", placeholder: "(?i)(figma|excalidraw)", autocomplete: "off", spellcheck: "false" });
    const hint = toggle({});
    hint.checked = Boolean(cat?.ambiguous);
    const error = el("p", { class: "error", role: "alert", hidden: true });
    const save = button("Save rule", null, { kind: "primary", type: "submit" });
    const key = cat?.id || cat?.name || "";
    return el("form", {
      class: "form", novalidate: true, "aria-label": cat ? "Edit " + cat.name : "New rule",
      onkeydown: (evt) => { if (evt.key === "Escape") { evt.stopPropagation(); done(); } },
      onsubmit: (evt) => {
        evt.preventDefault();
        busy(save, async () => {
          error.hidden = true;
          try {
            if (!name.value.trim()) throw new Error("Give the rule a name.");
            if (!appRe.value.trim() && !titleRe.value.trim()) throw new Error("Fill in an app pattern, a title pattern, or both.");
            if (priority.problem()) throw new Error("Priority: " + priority.problem());
            const activity = activityInfo(as.value);
            const next = {
              name: name.value.trim(), group: activity ? activity.group : as.value, activity: activity ? activity.id : null,
              priority: Number(priority.input.value), appRegex: appRe.value.trim(), titleRegex: titleRe.value.trim(), ambiguous: hint.checked,
            };
            if (cat) {
              const before = { ambiguous: false, appRegex: "", titleRegex: "", priority: 0, ...cat, group: groupId(cat.group), activity: (cat.activity && groupId(cat.activity)) || null };
              const set = Object.fromEntries(Object.entries(next).filter(([k, v]) => v !== before[k]));
              if (Object.keys(set).length) await saveConfig({ edit: { list: "categories", op: "update", key, was: cat, set } });
            } else {
              await saveConfig({ edit: { list: "categories", op: "add", item: next } });
            }
            done();
            toast("Saved " + categoryName(next.name));
          } catch (err) {
            error.textContent = err.message;
            error.hidden = false;
          }
        });
      },
    },
    el("div", { class: "form-line" }, field("Name", name, "Limits find a rule by this name."), field("Counts as", as), el("div", { class: "field" }, el("span", null, "Priority"), priority)),
    field("App pattern", appRe), field("Title pattern", titleRe),
    el("label", { class: "switch-line" }, hint, el("span", null, "Only a hint: let the guess decide")),
    error,
    el("div", { class: "form-foot" }, save, button("Cancel", done), cat ? confirmButton("Delete rule", "Delete it?", async () => {
      try {
        await saveConfig({ edit: { list: "categories", op: "delete", key, was: cat } });
        done();
        toast("Deleted " + categoryName(cat.name), { undo: () => saveConfig({ edit: { list: "categories", op: "add", item: cat } }).then(() => toast("Undone")) });
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      }
    }) : null));
  }

  // ---------- Icon ----------
  function iconSettings() {
    const names = { peak: "Peak", badge: "Badge" };
    const cards = el("div", { class: "profiles marks", role: "radiogroup", "aria-label": "Icon" });
    const node = row("For the bar and the popup", "", null);
    node.classList.add("stacked");
    node.appendChild(cards);
    const show = (name) => {
      for (const card of cards.children) {
        card.setAttribute("aria-checked", String(card.dataset.icon === name));
        card.tabIndex = card.dataset.icon === name ? 0 : -1;
      }
    };
    const pick = (card) => {
      if (card.getAttribute("aria-checked") === "true") return;
      show(card.dataset.icon);
      node.save(() => saveConfig(change("barIcon", card.dataset.icon)));
    };
    append(cards, Object.keys(MARKS).map((name) => el("button", { type: "button", role: "radio", data: { icon: name }, onclick: (evt) => pick(evt.currentTarget) },
      mark(name, 64), el("strong", null, names[name]))));
    radioKeys(cards, pick);
    syncers.push((cfg) => show(markIn(cfg)));
    return node;
  }

  // ---------- Your data ----------
  function dataSettings() {
    const link = el("a", { class: "btn", download: true }, "Download");
    const range = select([["today", "Today"], ["week", "Last 7 days"], ["month", "Last 30 days"], ["all", "Everything"]], "week", { "aria-label": "How much to save" });
    const format = segmented("File type", [["csv", "Spreadsheet"], ["aw-json", "ActivityWatch"]], "csv", (v) => { format.set(v); sync(); });
    const sync = () => link.setAttribute("href", "/api/export?format=" + format.value() + "&range=" + range.value);
    range.addEventListener("change", sync);
    sync();
    const wipe = (label, hint, target, action, question, done) => row(label, hint, confirmButton(action, question, async () => {
      try {
        await api("/api/data/clear", { target });
        state.trends = null;
        await refresh();
        toast(done);
      } catch (err) {
        toast(err.message, { error: true });
      }
    }, { "aria-label": label }));
    const copy = row("Save a copy of your history", "A CSV file for a spreadsheet, or a JSON file for the ActivityWatch app.", null);
    copy.classList.add("stacked");
    copy.appendChild(el("div", { class: "export" }, range, format, link));
    return [
      copy,
      wipe("Delete today", "Earlier days and your labels stay.", "today", "Delete", "Delete today?", "Today is deleted"),
      wipe("Delete all history", "Every day and session. Your labels stay.", "history", "Delete", "Delete every day?", "All history is deleted"),
      wipe("Forget my answers", "Guessing starts again from the built-in words. Your history stays.", "model", "Forget", "Forget every answer?", "Your answers are forgotten"),
      wipe("Delete everything", "All history and all your answers. Settings stay.", "all", "Delete", "Delete it all?", "Everything is deleted"),
    ];
  }

  // ---------- Guide: opens only when asked. Its words are in guide.js ----------
  // The topic about each page and part of Settings.
  const TOPIC_OF = {
    today: "today", trends: "trends", teach: "guesses", sessions: "sessions", notifications: "sessions", sounds: "sessions", labels: "labels",
    limits: "limits", bank: "bank", tracking: "today", guessing: "guesses", icon: "bar", data: "data",
  };

  function topicFor(view) {
    if (view === "today" && (!state.day?.firstDate || state.day.firstDate === today())) return "start"; // The first day.
    return TOPIC_OF[view === "settings" ? state.section : view] || "start";
  }

  function topics() {
    const cfg = state.config;
    const on = entries(cfg, "limits").filter((rule) => rule.enabled !== false && !state.skippedLimits.includes(cfg.limits.indexOf(rule)));
    const day = state.day;
    return guideTopics({
      el, swatch, disclosure, duration, plural, cfg, groupInfo, inGroup, ruleSentence, closesWindows, limits: on, warnings: warningTimes(cfg),
      bankLeft: day?.date === today() && day.summary.activeSec && cfg.enabled !== false ? day.playBank.remainingSec : null,
    });
  }

  function renderGuide() {
    if (state.view !== "guide") return;
    const view = $("view-guide");
    if (!state.config) {
      clear(view, state.failed.config ? problem(state.failed.config.what, state.failed.config.err, loadSettings) : loading());
      return;
    }
    const all = topics();
    const now = all.find((t) => t.id === state.topic) || all[0];
    if (!view.querySelector(".settings")) {
      clear(view,
        el("header", { class: "view-head" }, el("div", null, el("h1", null, "Guide"), el("p", { class: "lead" }, "Read what you need. You do not have to read all of it.")),
          el("a", { class: "btn", id: "guide-back", onclick: () => { state.goingBack = true; } }, icon("left"), el("span"))),
        el("div", { class: "settings" },
          el("nav", { class: "side", "aria-label": "Guide topics" }, all.map((t) => el("a", { href: "#guide/" + t.id, data: { section: t.id } }, t.name))),
          el("article", { class: "group", id: "guide-topic", tabindex: -1 }, el("div"))));
    }
    const { address } = state.guideFrom;
    $("guide-back").setAttribute("href", "#" + address);
    $("guide-back").lastChild.textContent = "Back to " + document.querySelector(".tab[data-view=" + address.split("/")[0] + "]").textContent;
    markSide("guide", now.id);
    const article = $("guide-topic");
    const next = el("div", { class: "topic" }, el("h2", null, now.name), now.body());
    if (article.getAttribute("aria-label") === now.name) { // What the reader opened stays open.
      const opened = article.querySelectorAll("details");
      next.querySelectorAll("details").forEach((d, i) => { d.open = Boolean(opened[i]?.open); });
    }
    if (article.firstChild.isEqualNode(next)) return; // Nothing new, so nothing moves under the reader.
    const had = article !== document.activeElement && article.contains(document.activeElement);
    article.setAttribute("aria-label", now.name);
    article.replaceChildren(next);
    if (had) article.focus({ preventScroll: true });
  }

  // "#guide" alone means the topic about the page it was opened from.
  function openTopic(id, from, first) {
    const topic = id || (from ? topicFor(from) : state.topic || "start");
    if (!id) window.history.replaceState(null, "", "#guide/" + topic);
    if (topic !== state.topic || !id) window.scrollTo(0, 0);
    state.topic = topic;
    renderGuide();
    if (!first) ($("guide-topic") || $("main")).focus({ preventScroll: true });
  }

  // ---------- Moving around ----------
  function route(first) {
    const [name, section] = window.location.hash.slice(1).split("/");
    const view = VIEWS.includes(name) ? name : "today";
    const from = state.view;
    const scroll = state.goingBack ? state.guideFrom.scroll : 0;
    const back = state.goingBack && from === "guide";
    state.goingBack = false;
    closeMenu();
    hideTip();
    if (view !== state.view) {
      if (view === "guide" && from) state.guideFrom = { address: from === "settings" ? from + "/" + state.section : from, scroll: window.scrollY };
      state.view = view;
      for (const v of VIEWS) $("view-" + v).hidden = v !== view;
      for (const tab of document.querySelectorAll(".tab")) {
        if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
        else tab.removeAttribute("aria-current");
      }
      if (view === "guide") $("btn-guide").setAttribute("aria-current", "page");
      else $("btn-guide").removeAttribute("aria-current");
      window.scrollTo(0, 0);
      if (view === "trends" && !state.trends && !first) {
        renderTrends();
        loadTrends();
      }
    }
    if (view === "settings") openSection(section, first);
    if (view === "guide") openTopic(section, from === "guide" ? "" : from, first);
    if (from !== "guide" || view === "guide") return;
    // Back puts the page and the keyboard where they were. Another link hands the keyboard to the page it opened.
    if (back) {
      window.scrollTo(0, scroll);
      $("btn-guide").focus({ preventScroll: true });
    } else if (view !== "settings" && !document.activeElement?.closest(".tabs")) {
      $("main").focus({ preventScroll: true });
    }
  }

  // "#settings" alone means the section used last, and the address then says which one that is.
  function openSection(id, first) {
    const known = SECTIONS.some(([name]) => name === id);
    const section = known ? id : state.section || SECTIONS[0][0];
    const address = "#settings/" + section;
    if (!known) window.history.replaceState(null, "", address);
    document.querySelector(".tab[data-view=settings]").setAttribute("href", address);
    if (section !== state.section) window.scrollTo(0, 0);
    state.section = section;
    showSection();
    // The tab at the top keeps the keyboard. A link in the page hands it to what it opened.
    if (!first && !document.activeElement?.closest(".tabs")) $("set-" + section)?.focus({ preventScroll: true });
  }

  function wire() {
    window.addEventListener("hashchange", () => route());
    document.querySelector(".skip-link").addEventListener("click", (evt) => {
      evt.preventDefault(); // The address names the view.
      $("main").focus();
    });
    $("menu").addEventListener("keydown", menuKeys);
    // One change at a time, without taking the keyboard off the switch as disabling it would.
    $("power").addEventListener("click", (evt) => { if (evt.currentTarget.getAttribute("aria-busy") === "true") evt.preventDefault(); });
    $("power").addEventListener("change", setPower);
    document.addEventListener("pointerdown", (evt) => {
      if (!$("menu").contains(evt.target) && !menuAnchor?.contains(evt.target)) closeMenu();
    });
    window.addEventListener("scroll", () => { closeMenu(); hideTip(); }, { passive: true });
    window.addEventListener("resize", () => { closeMenu(); hideTip(); });
    $("btn-refresh").addEventListener("click", (evt) => busy(evt.currentTarget, async () => {
      await refresh();
      if ($("offline").hidden) announce("Refreshed");
    }));
    $("btn-retry").addEventListener("click", (evt) => busy(evt.currentTarget, refresh));
    // Coming back to the page shows what happened meanwhile.
    window.addEventListener("focus", () => {
      if (Date.now() - state.loadedAt < 30000 || !$("menu").hidden || document.activeElement?.closest?.("form, .confirm")) return;
      refresh();
    });
  }

  async function init() {
    state.date = today();
    wire();
    route(true);
    const beat = () => api("/api/heartbeat", {}).catch(() => {});
    beat();
    window.setInterval(beat, 15000);
    for (const view of VIEWS) append($("view-" + view), loading());
    await loadTheme().catch(() => {});
    await refresh();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
