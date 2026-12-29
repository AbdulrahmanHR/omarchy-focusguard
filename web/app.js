"use strict";

(() => {
  const SVG_NS = "http://www.w3.org/2000/svg";

  const VIEW_META = {
    overview: {
      title: "Overview & Charts",
      subtitle: "Real-time local activity analytics",
    },
    insights: {
      title: "Insights & AI Model",
      subtitle: "Focus sessions, reminders, distraction triggers, and local self-training classifier",
    },
    limits: {
      title: "Limits & Controls",
      subtitle: "Enforcement mode, focus sessions, Chill Bank, study keywords, and limit rules",
    },
    categories: {
      title: "Categories",
      subtitle: "Priority-ordered regex rules for window classification",
    },
    export: {
      title: "Export & Data",
      subtitle: "Download ActivityWatch JSON/CSV archives or clear stored data",
    },
  };

  const state = {
    view: "overview",
    range: "today",
    topListMode: "apps",
    topSearch: "",
    overview: null,
    insights: null,
    coach: null,
    config: null,
    sounds: null,
    heartbeatTimer: null,
  };

  // The two activities of each group, the first in the group's own color.
  const ACTIVITIES = [
    { id: "working", group: "work", label: "Working", color: "var(--green)" },
    { id: "studying", group: "work", label: "Studying", color: "var(--green-2)" },
    { id: "playing", group: "play", label: "Playing", color: "var(--red)" },
    { id: "chilling", group: "play", label: "Chilling", color: "var(--red-2)" },
  ];

  // ---------- DOM & SVG Helpers (Safe, zero innerHTML) ----------
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "className") node.className = String(v);
        else if (k === "textContent") node.textContent = String(v);
        else if (k === "dataset" && typeof v === "object") {
          for (const [dk, dv] of Object.entries(v)) {
            node.dataset[dk] = String(dv);
          }
        } else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k in node && typeof v === "boolean") {
          node[k] = v;
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (children !== undefined && children !== null) {
      const list = Array.isArray(children) ? children : [children];
      for (const child of list) {
        if (child === null || child === undefined || child === false) continue;
        if (typeof child === "string" || typeof child === "number") {
          node.appendChild(document.createTextNode(String(child)));
        } else {
          node.appendChild(child);
        }
      }
    }
    return node;
  }

  function svgEl(tag, attrs, children) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        if (k === "textContent") node.textContent = String(v);
        else node.setAttribute(k, String(v));
      }
    }
    if (children !== undefined && children !== null) {
      const list = Array.isArray(children) ? children : [children];
      for (const child of list) {
        if (child === null || child === undefined) continue;
        node.appendChild(child);
      }
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function $(id) {
    return document.getElementById(id);
  }

  // ---------- Formatting ----------
  function fmtDuration(seconds) {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 60) return s + "s";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (h > 0) return h + "h " + String(m).padStart(2, "0") + "m";
    return m + "m";
  }

  function fmtMinutes(minutes) {
    const m = Math.max(0, Number(minutes) || 0);
    if (m < 1) return "0m";
    return fmtDuration(Math.round(m * 60));
  }

  function fmtClock(ts) {
    const d = new Date(Number(ts) * 1000);
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    return hh + ":" + mm;
  }

  function groupLabel(group) {
    const g = String(group || "neutral").toLowerCase();
    if (g === "work" || g === "productivity") return "Focus";
    if (g === "play") return "Chill";
    if (g === "afk") return "AFK";
    return "Neutral";
  }

  function groupColorVar(group) {
    const g = String(group || "neutral").toLowerCase();
    if (g === "work" || g === "productivity") return "var(--green)";
    if (g === "play") return "var(--red)";
    if (g === "afk") return "color-mix(in srgb, var(--muted) 40%, transparent)";
    return "var(--neutral)";
  }

  function groupPillClass(group) {
    const g = String(group || "neutral").toLowerCase();
    if (g === "work" || g === "productivity") return "pill pill-work";
    if (g === "play") return "pill pill-play";
    return "pill pill-neutral";
  }

  function activityInfo(activity) {
    return ACTIVITIES.find((a) => a.id === activity) || null;
  }

  // What a window counts as: its activity if known, else its group.
  function labelText(group, activity) {
    const info = activityInfo(activity);
    return info ? info.label : groupLabel(group);
  }

  function labelPill(group, activity) {
    const info = activityInfo(activity);
    const dot = info ? el("i", { className: "dot" }) : null;
    if (dot) dot.style.background = info.color;
    return el("span", { className: groupPillClass(group) }, [dot, labelText(group, activity)]);
  }

  // Fills a select with "Automatic" (the name and the model decide) and the activities of one group.
  function fillActivitySelect(select, group, chosen) {
    clearNode(select);
    select.appendChild(el("option", { value: "", textContent: "Automatic" }));
    for (const a of ACTIVITIES.filter((x) => x.group === group)) {
      select.appendChild(el("option", { value: a.id, textContent: a.label }));
    }
    select.value = chosen || "";
    if (select.selectedIndex < 0) select.value = "";
  }

  // ---------- Toast & Tooltip ----------
  function showToast(message, kind) {
    const container = $("toast-container");
    if (!container) return;
    const toast = el("div", {
      className: "toast" + (kind ? " " + kind : ""),
      textContent: message,
    });
    container.appendChild(toast);
    window.setTimeout(() => {
      if (toast.parentNode) toast.parentNode.removeChild(toast);
    }, kind === "error" ? 8000 : 3200);
  }

  const tooltipNode = $("chart-tooltip");
  function showTooltip(evt, title, lines) {
    if (!tooltipNode) return;
    clearNode(tooltipNode);
    if (title) {
      tooltipNode.appendChild(el("div", { className: "tooltip-title", textContent: title }));
    }
    for (const line of lines || []) {
      tooltipNode.appendChild(el("div", { className: "tooltip-row", textContent: line }));
    }
    tooltipNode.classList.remove("hidden");
    moveTooltip(evt);
  }

  function moveTooltip(evt) {
    if (!tooltipNode || tooltipNode.classList.contains("hidden")) return;
    const pad = 14;
    const rect = tooltipNode.getBoundingClientRect();
    let left = evt.clientX + pad;
    let top = evt.clientY + pad;
    if (left + rect.width > window.innerWidth - 10) {
      left = Math.max(10, evt.clientX - rect.width - pad);
    }
    if (top + rect.height > window.innerHeight - 10) {
      top = Math.max(10, evt.clientY - rect.height - pad);
    }
    tooltipNode.style.left = left + "px";
    tooltipNode.style.top = top + "px";
  }

  function hideTooltip() {
    if (tooltipNode) tooltipNode.classList.add("hidden");
  }

  // ---------- API Client ----------
  async function apiGet(path) {
    const resp = await fetch(path, { cache: "no-store" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || "Request failed (" + resp.status + ")");
    }
    return data;
  }

  async function apiPost(path, body) {
    const resp = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body === undefined ? {} : body),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || "Request failed (" + resp.status + ")");
    }
    return data;
  }

  // ---------- Theme & Heartbeat ----------
  async function loadTheme() {
    try {
      const theme = await apiGet("/api/theme");
      const rootStyle = document.documentElement.style;
      const colors = ["accent", "green", "red", "yellow", "neutral"];
      const keys = ["bg", "surface", "fg", "muted", "on-accent", "on-red", "green-2", "red-2", ...colors, ...colors.map((c) => c + "-text")];
      for (const k of keys) {
        if (typeof theme[k] === "string" && theme[k].trim()) {
          rootStyle.setProperty("--" + k, theme[k].trim());
        }
      }
      // Lets the browser draw its own parts (time pickers, scrollbars) to match.
      if (theme["color-scheme"]) rootStyle.colorScheme = theme["color-scheme"];
    } catch (_) {
      // Fallback CSS variables remain active
    }
  }

  function setConnectionStatus(online) {
    const pill = $("connection-status");
    if (!pill) return;
    pill.classList.toggle("offline", !online);
    const label = pill.querySelector(".status-text");
    if (label) label.textContent = online ? "Connected" : "Disconnected";
  }

  function startHeartbeat() {
    const ping = async () => {
      try {
        await apiPost("/api/heartbeat", {});
        setConnectionStatus(true);
      } catch (_) {
        setConnectionStatus(false);
      }
    };
    ping();
    if (state.heartbeatTimer) window.clearInterval(state.heartbeatTimer);
    state.heartbeatTimer = window.setInterval(ping, 15000);
  }

  // ---------- Data Loading ----------
  async function loadOverview() {
    const data = await apiGet("/api/overview?range=" + encodeURIComponent(state.range));
    state.overview = data;
    renderOverview();
  }

  function insightDays() {
    return state.range === "month" ? 30 : state.range === "week" ? 7 : 14;
  }

  async function loadInsights() {
    const data = await apiGet("/api/insights?days=" + insightDays());
    state.insights = data;
    renderInsights();
    renderStreakKpi();
  }

  async function loadCoach() {
    try {
      state.coach = await apiGet("/api/coach?days=" + insightDays());
    } catch (err) {
      if (!state.coach) $("coach-empty").textContent = "Could not load your sessions. Press Refresh to try again.";
      throw err;
    }
    renderCoach();
  }

  async function loadConfig() {
    const cfg = await apiGet("/api/config");
    state.config = cfg;
    renderLimitsView();
    renderCategoriesView();
  }

  async function loadSounds() {
    state.sounds = await apiGet("/api/sounds");
    renderSounds();
    renderVolume();
  }

  // Headphones may have been plugged in or out since the page was drawn.
  async function checkSoundOutput() {
    if (!state.sounds) return;
    const { output } = await apiGet("/api/sounds");
    if (output?.id === state.sounds.output?.id || $("coach-volume").matches(":active")) return;
    state.sounds.output = output;
    renderVolume();
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadInsights(), loadCoach(), loadConfig(), loadSounds()]);
    } catch (err) {
      showToast(err.message || "Failed to load dashboard data", "error");
    }
  }

  // Only what was edited, one level deep into settings groups.
  function configChanges(before, after) {
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const isGroup = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
    const changes = {};
    for (const key of Object.keys(after)) {
      if (same(before[key], after[key])) continue;
      if (!isGroup(before[key]) || !isGroup(after[key])) {
        changes[key] = after[key];
        continue;
      }
      changes[key] = {};
      for (const sub of Object.keys(after[key])) {
        if (!same(before[key][sub], after[key][sub])) changes[key][sub] = after[key][sub];
      }
    }
    return changes;
  }

  async function saveConfigAndReload(nextCfg, successMsg) {
    await postConfig({ changes: configChanges(state.config || {}, nextCfg) }, successMsg);
  }

  // Rules, categories, and keywords are saved one item at a time, so a page that
  // was open for a while cannot bring back or drop the others.
  async function saveListItem(edit, successMsg) {
    return postConfig({ edit }, successMsg);
  }

  async function postConfig(body, successMsg) {
    try {
      const res = await apiPost("/api/config", body);
      state.config = res.config;
      renderLimitsView();
      renderCategoriesView();
      showToast(successMsg || "Configuration saved", "success");
      return true;
    } catch (err) {
      showToast(err.message || "Failed to save configuration", "error");
      await loadConfig().catch(() => {});
      return false;
    }
  }

  // ---------- View 1: Overview & Charts ----------
  function renderStreakKpi() {
    const streaks = state.insights && state.insights.streaks ? state.insights.streaks : null;
    const longest = streaks ? Number(streaks.longestFocusMin || 0) : 0;
    const avg = streaks ? Number(streaks.avgFocusMin || 0) : 0;
    const cur = streaks ? Number(streaks.currentStreakMin || 0) : 0;

    $("kpi-streak").textContent = fmtMinutes(longest);
    if (cur > 0) {
      $("kpi-streak-sub").textContent = "Current: " + fmtMinutes(cur) + " · Avg: " + fmtMinutes(avg);
    } else if (avg > 0) {
      $("kpi-streak-sub").textContent = "Avg session: " + fmtMinutes(avg);
    } else {
      $("kpi-streak-sub").textContent = "Uninterrupted focus";
    }
  }

  function renderOverview() {
    const data = state.overview;
    if (!data) return;

    const summary = data.summary || {};
    const workSec = Number(summary.workSec || 0);
    const playSec = Number(summary.playSec || 0);
    const neutralSec = Number(summary.neutralSec || 0);
    const afkSec = Number(summary.afkSec || 0);
    const focusTotal = workSec + playSec;
    const prodPct = focusTotal > 0 ? Math.round((workSec / focusTotal) * 100) : 0;

    $("kpi-work").textContent = fmtDuration(workSec);
    $("kpi-work-sub").textContent = "Neutral: " + fmtDuration(neutralSec);
    $("kpi-play").textContent = fmtDuration(playSec);
    $("kpi-play-sub").textContent = "AFK: " + fmtDuration(afkSec);
    $("kpi-pct").textContent = prodPct + "%";
    $("kpi-pct-sub").textContent = focusTotal > 0 ? fmtDuration(focusTotal) + " Focus + Chill" : "No tracked focus yet";

    const pb = data.playBank || {};
    if (pb.enabled === false) {
      $("kpi-playbank").textContent = "Off";
      $("kpi-playbank-sub").textContent = "Chill Bank disabled";
    } else {
      $("kpi-playbank").textContent = fmtDuration(pb.remainingSec || 0);
      $("kpi-playbank-sub").textContent = "Earned " + fmtDuration(pb.earnedSec || 0) + " today";
    }

    renderStreakKpi();
    renderActivities(summary);
    renderTimeline(data.timeline || [], data.date);
    renderDailyTrend(data.daily || []);
    renderDonut(data.categories || []);
    renderTopList();
  }

  function renderActivities(summary) {
    const container = $("activities-container");
    clearNode(container);
    const when = { today: "Today", week: "Last 7 days", month: "Last 30 days" }[state.range];
    $("activities-desc").textContent = when + ": what your Focus and Chill time went to";

    const seconds = summary.activities || {};
    for (const group of ["work", "play"]) {
      const parts = ACTIVITIES.filter((a) => a.group === group).map((a) => ({ ...a, sec: Number(seconds[a.id] || 0) }));
      const total = parts.reduce((acc, a) => acc + a.sec, 0);
      const pct = (sec) => (total > 0 ? Math.round((sec / total) * 100) : 0);

      const bar = el("div", {
        className: "activity-bar" + (total > 0 ? "" : " is-empty"),
        role: "img",
        "aria-label": groupLabel(group) + ": " + parts.map((a) => a.label + " " + fmtDuration(a.sec)).join(", "),
      }, parts.filter((a) => a.sec > 0).map((a) => {
        const seg = el("div", { className: "activity-seg" });
        seg.style.flexGrow = String(a.sec);
        seg.style.background = a.color;
        seg.addEventListener("mouseenter", (evt) => {
          showTooltip(evt, a.label, [fmtDuration(a.sec) + ", " + pct(a.sec) + "% of " + groupLabel(group)]);
        });
        seg.addEventListener("mousemove", moveTooltip);
        seg.addEventListener("mouseleave", hideTooltip);
        return seg;
      }));

      container.appendChild(el("div", { className: "activity-group" }, [
        el("div", { className: "activity-head" }, [
          el("span", { textContent: groupLabel(group) }),
          el("span", { textContent: total > 0 ? fmtDuration(total) : "No time yet" }),
        ]),
        bar,
        el("div", { className: "activity-row" }, parts.map((a) => {
          const dot = el("i", { className: "dot" });
          dot.style.background = a.color;
          return el("div", { className: "activity-item" }, [
            dot,
            el("span", { className: "activity-name", textContent: a.label }),
            el("span", { className: "activity-val" }, [
              fmtDuration(a.sec),
              total > 0 ? el("small", { textContent: pct(a.sec) + "%" }) : null,
            ]),
          ]);
        })),
      ]));
    }
  }

  function renderTimeline(spans, dateStr) {
    const container = $("timeline-container");
    clearNode(container);

    // Determine local day start/end for dateStr (YYYY-MM-DD)
    let dayStart;
    if (typeof dateStr === "string" && /^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
      const parts = dateStr.split("-").map(Number);
      dayStart = new Date(parts[0], parts[1] - 1, parts[2], 0, 0, 0).getTime() / 1000;
    } else {
      const now = new Date();
      dayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0).getTime() / 1000;
    }
    const dayEnd = dayStart + 86400;

    const daySpans = (spans || []).filter((s) => Number(s.endTs) > dayStart && Number(s.startTs) < dayEnd);

    const width = 960;
    const height = 94;
    const padL = 16;
    const padR = 16;
    const trackW = width - padL - padR;
    const trackY = 18;
    const trackH = 42;

    const svg = svgEl("svg", { viewBox: "0 0 " + width + " " + height, role: "img", "aria-label": "24-hour activity timeline" });

    // Background track
    svg.appendChild(svgEl("rect", {
      x: padL,
      y: trackY,
      width: trackW,
      height: trackH,
      rx: 8,
      fill: "var(--bg)",
      stroke: "var(--border)",
      "stroke-width": 1,
    }));

    // Hour grid ticks (00, 03, 06, ..., 24)
    for (let h = 0; h <= 24; h += 3) {
      const x = padL + (h / 24) * trackW;
      svg.appendChild(svgEl("line", {
        x1: x,
        y1: trackY,
        x2: x,
        y2: trackY + trackH + 6,
        stroke: "var(--border)",
        "stroke-width": 1,
      }));
      svg.appendChild(svgEl("text", {
        x: x,
        y: trackY + trackH + 22,
        "text-anchor": h === 0 ? "start" : h === 24 ? "end" : "middle",
        fill: "var(--muted)",
        "font-size": 11,
        "font-family": "var(--font-mono)",
        textContent: String(h).padStart(2, "0") + ":00",
      }));
    }

    if (daySpans.length === 0) {
      svg.appendChild(svgEl("text", {
        x: padL + trackW / 2,
        y: trackY + trackH / 2 + 4,
        "text-anchor": "middle",
        fill: "var(--muted)",
        "font-size": 12,
        textContent: "No tracked spans for " + (dateStr || "today") + " yet.",
      }));
      container.appendChild(svg);
      return;
    }

    const clipId = "timeline-track-clip";
    const defs = svgEl("defs");
    const clip = svgEl("clipPath", { id: clipId });
    clip.appendChild(svgEl("rect", { x: padL, y: trackY, width: trackW, height: trackH, rx: 8 }));
    defs.appendChild(clip);
    svg.appendChild(defs);

    const gSpans = svgEl("g", { "clip-path": "url(#" + clipId + ")" });

    for (const sp of daySpans) {
      const s = Math.max(dayStart, Number(sp.startTs));
      const e = Math.min(dayEnd, Number(sp.endTs));
      if (e <= s) continue;
      const x = padL + ((s - dayStart) / 86400) * trackW;
      const w = Math.max(1.5, ((e - s) / 86400) * trackW);
      const grp = sp.isAfk ? "afk" : (sp.group || "neutral");
      const rect = svgEl("rect", {
        x: x.toFixed(2),
        y: trackY + 2,
        width: w.toFixed(2),
        height: trackH - 4,
        fill: groupColorVar(grp),
        class: "timeline-span",
      });

      const more = Number(sp.merged || 1) - 1;
      const appName = sp.isAfk ? "Away (AFK)" : (sp.app || "Unknown App") + (more > 0 ? " and " + more + " more windows" : "");
      const titleText = sp.isAfk ? "Idle / Away" : (sp.title || "(no title)");
      const catText = sp.isAfk ? "AFK" : (sp.category || "Uncategorized");
      const rangeText = fmtClock(s) + " – " + fmtClock(e) + " (" + fmtDuration(e - s) + ")";

      rect.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, appName, [
          titleText,
          "Category: " + catText,
          "Counts as: " + groupLabel(grp) + (!sp.isAfk && activityInfo(sp.activity) ? " · " + labelText(grp, sp.activity) : ""),
          "Time: " + rangeText,
        ]);
      });
      rect.addEventListener("mousemove", moveTooltip);
      rect.addEventListener("mouseleave", hideTooltip);

      gSpans.appendChild(rect);
    }

    svg.appendChild(gSpans);
    container.appendChild(svg);
  }

  // ", Working 1h 05m, Studying 20m" for a tooltip line, or nothing without data.
  function activitySplit(seconds, group) {
    return ACTIVITIES.filter((a) => a.group === group && Number((seconds || {})[a.id] || 0) > 0)
      .map((a) => ", " + a.label + " " + fmtDuration(seconds[a.id]))
      .join("");
  }

  function renderDailyTrend(daily) {
    const container = $("trend-container");
    clearNode(container);

    const series = Array.isArray(daily) ? daily : [];
    const titleEl = $("trend-title");
    if (titleEl) {
      titleEl.textContent = "Daily Trend (" + series.length + " Days · Focus vs Chill)";
    }

    if (series.length === 0) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No daily history available yet." }));
      return;
    }

    const width = 960;
    const height = 210;
    const padL = 44;
    const padR = 16;
    const padT = 16;
    const padB = 34;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    let maxHours = 1;
    for (const d of series) {
      const h = (Number(d.workSec || 0) + Number(d.playSec || 0)) / 3600;
      if (h > maxHours) maxHours = h;
    }
    const yMax = Math.max(1, Math.ceil(maxHours));

    const svg = svgEl("svg", { viewBox: "0 0 " + width + " " + height, role: "img", "aria-label": "Daily trend stacked bar chart" });

    // Horizontal grid lines
    const steps = Math.min(4, yMax);
    for (let i = 0; i <= steps; i++) {
      const val = (yMax / steps) * i;
      const y = padT + plotH - (val / yMax) * plotH;
      svg.appendChild(svgEl("line", {
        x1: padL,
        y1: y,
        x2: padL + plotW,
        y2: y,
        stroke: "var(--border)",
        "stroke-width": 1,
      }));
      svg.appendChild(svgEl("text", {
        x: padL - 8,
        y: y + 4,
        "text-anchor": "end",
        fill: "var(--muted)",
        "font-size": 11,
        "font-family": "var(--font-mono)",
        textContent: val.toFixed(val % 1 === 0 ? 0 : 1) + "h",
      }));
    }

    const slotW = plotW / series.length;
    const barW = Math.max(6, Math.min(36, slotW * 0.62));
    const labelEvery = series.length > 14 ? Math.ceil(series.length / 10) : 1;

    series.forEach((d, idx) => {
      const workSec = Number(d.workSec || 0);
      const playSec = Number(d.playSec || 0);
      const workH = (workSec / 3600 / yMax) * plotH;
      const playH = (playSec / 3600 / yMax) * plotH;
      const x = padL + idx * slotW + (slotW - barW) / 2;
      const baseY = padT + plotH;

      const g = svgEl("g", { style: "cursor:pointer" });

      if (workH > 0) {
        g.appendChild(svgEl("rect", {
          x: x.toFixed(2),
          y: (baseY - workH).toFixed(2),
          width: barW.toFixed(2),
          height: workH.toFixed(2),
          rx: 2,
          fill: "var(--green)",
        }));
      }
      if (playH > 0) {
        g.appendChild(svgEl("rect", {
          x: x.toFixed(2),
          y: (baseY - workH - playH).toFixed(2),
          width: barW.toFixed(2),
          height: playH.toFixed(2),
          rx: 2,
          fill: "var(--red)",
        }));
      }

      // Invisible hit target for easy hover
      g.appendChild(svgEl("rect", {
        x: (padL + idx * slotW).toFixed(2),
        y: padT,
        width: slotW.toFixed(2),
        height: plotH,
        fill: "transparent",
      }));

      const dateText = String(d.date || "");
      const totalFocus = workSec + playSec;
      const pct = totalFocus > 0 ? Math.round((workSec / totalFocus) * 100) : 0;
      g.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, dateText, [
          "Focus: " + fmtDuration(workSec) + " (" + pct + "%)" + activitySplit(d.activities, "work"),
          "Chill: " + fmtDuration(playSec) + activitySplit(d.activities, "play"),
          "Neutral: " + fmtDuration(d.neutralSec || 0),
        ]);
      });
      g.addEventListener("mousemove", moveTooltip);
      g.addEventListener("mouseleave", hideTooltip);
      svg.appendChild(g);

      if (idx % labelEvery === 0 || idx === series.length - 1) {
        const shortLabel = dateText.length >= 10 ? dateText.slice(5) : dateText;
        svg.appendChild(svgEl("text", {
          x: (padL + idx * slotW + slotW / 2).toFixed(2),
          y: height - 10,
          "text-anchor": "middle",
          fill: "var(--muted)",
          "font-size": 11,
          "font-family": "var(--font-mono)",
          textContent: shortLabel,
        }));
      }
    });

    container.appendChild(svg);
  }

  function renderDonut(categories) {
    const svgWrap = $("donut-container");
    const legendWrap = $("donut-legend");
    clearNode(svgWrap);
    clearNode(legendWrap);

    const list = (categories || []).filter((c) => Number(c.seconds || 0) > 0);
    const total = list.reduce((acc, c) => acc + Number(c.seconds || 0), 0);

    if (total <= 0) {
      svgWrap.appendChild(el("div", { className: "empty-state", textContent: "No category data yet." }));
      return;
    }

    // A slice is a shade of its group's color, so Focus never looks like Neutral.
    const shades = [100, 74, 52, 36];
    const seenInGroup = new Map();
    const sliceColor = (group) => {
      const base = groupColorVar(group);
      const nth = seenInGroup.get(base) || 0;
      seenInGroup.set(base, nth + 1);
      return "color-mix(in srgb, " + base + " " + shades[Math.min(nth, shades.length - 1)] + "%, var(--surface))";
    };

    const size = 180;
    const cx = size / 2;
    const cy = size / 2;
    const r = 64;
    const strokeW = 22;
    const circ = 2 * Math.PI * r;

    const svg = svgEl("svg", { viewBox: "0 0 " + size + " " + size, width: size, height: size, role: "img", "aria-label": "Categories donut chart" });

    svg.appendChild(svgEl("circle", {
      cx,
      cy,
      r,
      fill: "none",
      stroke: "var(--bg)",
      "stroke-width": strokeW,
    }));

    let offset = 0;
    list.forEach((cat) => {
      const sec = Number(cat.seconds || 0);
      const frac = sec / total;
      const dashLen = frac * circ;
      const color = sliceColor(cat.group);

      const seg = svgEl("circle", {
        cx,
        cy,
        r,
        fill: "none",
        stroke: color,
        "stroke-width": strokeW,
        "stroke-dasharray": dashLen.toFixed(2) + " " + circ.toFixed(2),
        "stroke-dashoffset": (-offset).toFixed(2),
        transform: "rotate(-90 " + cx + " " + cy + ")",
        style: "cursor:pointer",
      });

      const pct = Math.round(frac * 100);
      seg.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, cat.name || "Uncategorized", [
          "Group: " + groupLabel(cat.group),
          "Time: " + fmtDuration(sec) + " (" + pct + "%)",
        ]);
      });
      seg.addEventListener("mousemove", moveTooltip);
      seg.addEventListener("mouseleave", hideTooltip);
      svg.appendChild(seg);
      offset += dashLen;

      // Legend item
      const dot = el("span", { className: "dot" });
      dot.style.background = color;
      legendWrap.appendChild(
        el("div", { className: "donut-legend-row" }, [
          dot,
          el("span", { className: "donut-legend-name", textContent: cat.name || "Uncategorized" }),
          el("span", { className: "donut-legend-val", textContent: fmtDuration(sec) + " (" + pct + "%)" }),
        ])
      );
    });

    svg.appendChild(svgEl("text", {
      x: cx,
      y: cy - 3,
      "text-anchor": "middle",
      fill: "var(--fg)",
      "font-size": 17,
      "font-weight": 700,
      textContent: fmtDuration(total),
    }));
    svg.appendChild(svgEl("text", {
      x: cx,
      y: cy + 15,
      "text-anchor": "middle",
      fill: "var(--muted)",
      "font-size": 11,
      textContent: "Total active",
    }));

    svgWrap.appendChild(svg);
  }

  function renderTopList() {
    const container = $("top-list-container");
    clearNode(container);
    if (!state.overview) return;

    const raw = state.topListMode === "titles"
      ? (state.overview.topTitles || [])
      : (state.overview.topApps || []);

    const q = state.topSearch.trim().toLowerCase();
    const filtered = q
      ? raw.filter((item) => {
          const hay = [item.app, item.title, item.category, groupLabel(item.group), labelText(item.group, item.activity)].filter(Boolean).join(" ").toLowerCase();
          return hay.includes(q);
        })
      : raw;

    if (filtered.length === 0) {
      container.appendChild(el("div", {
        className: "empty-state",
        textContent: q ? "No matching items for your filter." : "No activity recorded yet.",
      }));
      return;
    }

    const maxSec = Math.max(1, ...filtered.map((i) => Number(i.seconds || 0)));

    for (const item of filtered) {
      const sec = Number(item.seconds || 0);
      const pct = Math.max(2, Math.round((sec / maxSec) * 100));
      const primary = state.topListMode === "titles"
        ? (item.title || "(untitled)")
        : (item.app || "Unknown");
      const meta = state.topListMode === "titles"
        ? ((item.app || "") + (item.category ? " · " + item.category : ""))
        : (item.category || "Uncategorized");

      const fill = el("div", { className: "bar-fill" });
      fill.style.width = pct + "%";
      const activity = activityInfo(item.activity);
      fill.style.background = activity ? activity.color : groupColorVar(item.group);

      container.appendChild(
        el("div", { className: "ranked-item" }, [
          el("div", { className: "ranked-top" }, [
            el("span", { className: "ranked-name", textContent: primary, title: primary }),
            labelPill(item.group, item.activity),
            el("span", { className: "ranked-val", textContent: fmtDuration(sec) }),
          ]),
          el("div", { className: "ranked-meta", textContent: meta }),
          el("div", { className: "bar-track" }, [fill]),
        ])
      );
    }
  }

  // ---------- View 2: Insights & AI Model ----------
  function renderInsights() {
    const data = state.insights;
    if (!data) return;

    renderHeatmap(data.peakHours || []);
    renderTriggers(data.distractionTriggers || []);
    renderMlCard(data.ml || {});
    renderReviewQueue(data.reviewQueue || []);
  }

  // Reminder kinds in the order a day usually brings them, in the user's words.
  const COACH_KINDS = [
    { kind: "nudge", label: "Time to do something useful", hint: "A while without Focus" },
    { kind: "stand", label: "Get up", hint: "A long time without a pause" },
    { kind: "drift", label: "You drifted", hint: "Chill during a session" },
    { kind: "break", label: "Take the break", hint: "Focus time reached" },
    { kind: "resume", label: "Break is over", hint: "Time to start again" },
  ];

  function countOf(value) {
    return Math.max(0, Math.round(Number(value) || 0));
  }

  // Splits a reminder count into followed, ignored, and not decided yet.
  function reminderCounts(raw) {
    const followed = countOf(raw && raw.followed);
    const ignored = countOf(raw && raw.ignored);
    const sent = Math.max(countOf(raw && raw.sent), followed + ignored);
    return { sent, followed, ignored, open: sent - followed - ignored };
  }

  function renderCoach() {
    const data = state.coach;
    if (!data) return;

    const sessions = data.sessions || {};
    const kinds = COACH_KINDS.map((k) => ({ ...k, ...reminderCounts((data.reminders || {})[k.kind]) }));
    const total = { sent: 0, followed: 0, ignored: 0, open: 0 };
    for (const k of kinds) for (const key of Object.keys(total)) total[key] += k[key];

    const days = countOf(data.days);
    $("coach-desc").textContent = "Last " + days + " days: how often you finish a session and act on a reminder";

    const empty = countOf(sessions.started) === 0 && total.sent === 0;
    $("coach-body").classList.toggle("hidden", empty);
    const emptyNode = $("coach-empty");
    emptyNode.classList.toggle("hidden", !empty);
    if (empty) {
      clearNode(emptyNode);
      emptyNode.appendChild(el("div", { className: "coach-empty-title", textContent: "No focus sessions in the last " + days + " days" }));
      emptyNode.appendChild(el("div", {
        textContent: "Start one from the FocusGuard icon in the bar. Your sessions, breaks, and reminders will show up here.",
      }));
      return;
    }

    renderCoachStats(sessions, total);
    renderCoachDaily(Array.isArray(data.daily) ? data.daily : []);
    renderCoachKinds(kinds);
    renderCoachRecent(Array.isArray(data.recent) ? data.recent : []);
  }

  function renderCoachStats(sessions, total) {
    const container = $("coach-stats");
    clearNode(container);

    const started = countOf(sessions.started);
    const finished = countOf(sessions.finished);
    const due = countOf(sessions.breaksDue);
    const taken = countOf(sessions.breaksTaken);
    const drift = countOf(sessions.driftSec);

    const tile = (label, value, sub) => el("div", { className: "mini-stat" }, [
      el("span", { className: "mini-stat-label", textContent: label }),
      el("span", { className: "mini-stat-val", textContent: value }),
      el("span", { className: "kpi-sub", textContent: sub }),
    ]);
    const outOf = (part, whole) => (whole > 0 ? part + " of " + whole : "None yet");

    container.appendChild(tile(
      "Sessions finished",
      outOf(finished, started),
      started === 0 ? "No session started" : finished >= started ? "Every one you started" : (started - finished) + " not finished"
    ));
    container.appendChild(tile(
      "Focus time in sessions",
      fmtDuration(sessions.focusSec),
      drift > 0 ? fmtDuration(drift) + " drifted to Chill" : "No time lost to Chill"
    ));
    container.appendChild(tile(
      "Breaks taken",
      outOf(taken, due),
      due === 0 ? "No break was due" : taken >= due ? "Every one that was due" : (due - taken) + " not taken"
    ));
    container.appendChild(tile(
      "Reminders followed",
      outOf(total.followed, total.sent),
      total.sent === 0 ? "No reminder sent" : total.ignored + " ignored" + (total.open > 0 ? ", " + total.open + " undecided" : "")
    ));
  }

  function shortDay(dateStr) {
    const text = String(dateStr || "");
    return text.length >= 10 ? text.slice(5) : text;
  }

  // Followed grows up and ignored grows down from one zero line, on one scale,
  // so the two read apart without color.
  function renderCoachDaily(daily) {
    const container = $("coach-chart");
    const tbody = $("coach-table-body");
    clearNode(container);
    clearNode(tbody);

    const series = daily.map((d) => ({
      date: String(d.date || ""),
      sessions: countOf(d.sessions),
      finished: countOf(d.finished),
      followed: countOf(d.followed),
      ignored: countOf(d.ignored),
    }));

    for (const d of [...series].reverse()) {
      tbody.appendChild(el("tr", null, [
        el("th", { scope: "row", textContent: shortDay(d.date) }),
        el("td", { textContent: d.sessions > 0 ? d.finished + " of " + d.sessions : "–" }),
        el("td", { textContent: d.followed }),
        el("td", { textContent: d.ignored }),
      ]));
    }

    const followed = series.reduce((acc, d) => acc + d.followed, 0);
    const ignored = series.reduce((acc, d) => acc + d.ignored, 0);
    if (followed + ignored === 0) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No reminder was followed or ignored in these days." }));
      return;
    }

    const upMax = Math.max(1, ...series.map((d) => d.followed));
    const downMax = Math.max(1, ...series.map((d) => d.ignored));
    const unit = Math.min(24, 132 / (upMax + downMax));
    const labelEvery = series.length <= 7 ? 1 : Math.ceil(series.length / 5);

    const bar = (count, cls) => {
      const node = el("div", { className: "coach-bar " + cls });
      node.style.height = (count * unit).toFixed(1) + "px";
      return node;
    };
    const half = (cls, max, child) => {
      const node = el("div", { className: "coach-half " + cls }, child);
      node.style.height = (max * unit).toFixed(1) + "px";
      return node;
    };

    const plot = el("div", { className: "coach-plot" });
    series.forEach((d, idx) => {
      const labelled = (series.length - 1 - idx) % labelEvery === 0;
      const col = el("div", { className: "coach-day" }, [
        half("coach-up", upMax, d.followed > 0 ? bar(d.followed, "coach-bar-followed") : null),
        half("coach-down", downMax, d.ignored > 0 ? bar(d.ignored, "coach-bar-ignored") : null),
        el("div", { className: "coach-day-label" }, [el("span", { textContent: labelled ? shortDay(d.date) : "" })]),
      ]);
      col.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, d.date, [
          "Followed: " + d.followed,
          "Ignored: " + d.ignored,
          "Sessions finished: " + (d.sessions > 0 ? d.finished + " of " + d.sessions : "none started"),
        ]);
      });
      col.addEventListener("mousemove", moveTooltip);
      col.addEventListener("mouseleave", hideTooltip);
      plot.appendChild(col);
    });

    container.appendChild(el("div", {
      className: "coach-chart",
      role: "img",
      "aria-label": "Reminders per day over " + series.length + " days: " + followed + " followed, " + ignored + " ignored",
    }, [
      el("div", { className: "coach-axis" }, [
        half("coach-up", upMax, el("span", { textContent: upMax })),
        el("span", { className: "coach-axis-zero", textContent: "0" }),
        half("coach-down", downMax, el("span", { textContent: downMax })),
      ]),
      plot,
    ]));
  }

  function renderCoachKinds(kinds) {
    const container = $("coach-kinds");
    clearNode(container);
    const maxSent = Math.max(1, ...kinds.map((k) => k.sent));

    for (const k of kinds) {
      const parts = [];
      if (k.followed > 0) parts.push(k.followed + " followed");
      if (k.ignored > 0) parts.push(k.ignored + " ignored");
      if (k.open > 0) parts.push(k.open + " undecided");

      const segments = [["followed", k.followed], ["ignored", k.ignored], ["open", k.open]]
        .filter(([, count]) => count > 0)
        .map(([name, count]) => {
          const seg = el("div", { className: "coach-seg coach-seg-" + name });
          seg.style.flexGrow = String(count);
          return seg;
        });
      const barNode = el("div", { className: "coach-kind-bar", "aria-hidden": "true" }, segments);
      barNode.style.width = ((k.sent / maxSent) * 100).toFixed(1) + "%";

      container.appendChild(
        el("div", { className: "coach-kind" }, [
          el("div", { className: "coach-kind-top" }, [
            el("span", { className: "coach-kind-name", textContent: k.label }),
            el("span", {
              className: "coach-kind-count" + (k.sent > 0 ? "" : " text-muted"),
              textContent: parts.length ? parts.join(", ") : "None sent",
            }),
          ]),
          el("div", { className: "ranked-meta", textContent: k.hint }),
          k.sent > 0 ? barNode : null,
        ])
      );
    }
  }

  function renderCoachRecent(recent) {
    const container = $("coach-recent");
    clearNode(container);

    if (recent.length === 0) {
      container.appendChild(el("li", { className: "empty-state", textContent: "No reminders in these days." }));
      return;
    }

    const now = new Date();
    const dayText = (ts) => {
      const d = new Date(Number(ts) * 1000);
      const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
      const ago = Math.round((start(now) - start(d)) / 86400000);
      if (ago === 0) return "Today";
      if (ago === 1) return "Yesterday";
      return String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
    };
    const outcomes = {
      followed: ["dot dot-work", "Followed"],
      ignored: ["dot dot-play", "Ignored"],
    };

    for (const item of recent.slice(0, 8)) {
      const known = COACH_KINDS.find((k) => k.kind === item.kind);
      const [dotClass, outcomeText] = outcomes[item.outcome] || ["dot dot-open", "Undecided"];
      container.appendChild(
        el("li", { className: "coach-recent-row" }, [
          el("span", { className: "coach-recent-time", textContent: dayText(item.ts) + " " + fmtClock(item.ts) }),
          el("span", { className: "coach-recent-name", textContent: known ? known.label : "Reminder" }),
          el("span", { className: "legend-item coach-outcome" }, [el("i", { className: dotClass }), outcomeText]),
        ])
      );
    }
  }

  // Heat cells go from pale to strong, so their text is chosen per cell: the
  // theme's own if it reads (4.5:1), else black or white, whichever reads better.
  function setReadableText(node) {
    const luminance = (color) => {
      const parts = color.match(/[\d.]+/g).slice(0, 3).map(Number);
      const linear = parts.map((v) => {
        const c = color.startsWith("color(") ? v : v / 255;
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    };
    const style = getComputedStyle(node);
    const back = luminance(style.backgroundColor);
    const text = luminance(style.color);
    if ((Math.max(back, text) + 0.05) / (Math.min(back, text) + 0.05) >= 4.5) return;
    node.style.color = back > 0.179 ? "#000" : "#fff";
  }

  function renderHeatmap(peakHours) {
    const container = $("heatmap-container");
    clearNode(container);

    const byHour = new Map();
    for (const h of peakHours) byHour.set(Number(h.hour), h);

    for (let hour = 0; hour < 24; hour++) {
      const info = byHour.get(hour) || { hour, workSec: 0, playSec: 0, productivityPct: 0 };
      const workSec = Number(info.workSec || 0);
      const playSec = Number(info.playSec || 0);
      const hasData = workSec + playSec > 0;
      const pct = Math.round(Number(info.productivityPct || 0));

      const cell = el("div", { className: "heat-cell" }, [
        el("div", { className: "heat-hour", textContent: String(hour).padStart(2, "0") }),
        el("div", { className: "heat-pct", textContent: hasData ? pct + "%" : "–" }),
      ]);

      if (hasData) {
        if (pct >= 65) {
          const alpha = 18 + Math.round((pct / 100) * 42);
          cell.style.background = "color-mix(in srgb, var(--green) " + alpha + "%, var(--surface))";
        } else if (pct >= 35) {
          cell.style.background = "color-mix(in srgb, var(--yellow) 28%, var(--surface))";
        } else {
          cell.style.background = "color-mix(in srgb, var(--red) 30%, var(--surface))";
        }
      } else {
        cell.style.background = "var(--bg)";
      }

      cell.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, String(hour).padStart(2, "0") + ":00 – " + String((hour + 1) % 24).padStart(2, "0") + ":00", [
          "Focus: " + fmtDuration(workSec) + " (" + (hasData ? pct + "%" : "no data") + ")",
          "Chill: " + fmtDuration(playSec),
        ]);
      });
      cell.addEventListener("mousemove", moveTooltip);
      cell.addEventListener("mouseleave", hideTooltip);

      container.appendChild(cell);
      setReadableText(cell);
    }
  }

  function renderTriggers(triggers) {
    const container = $("triggers-container");
    clearNode(container);

    if (!triggers || triggers.length === 0) {
      container.appendChild(el("div", {
        className: "empty-state",
        textContent: "No focus → chill distraction triggers detected yet.",
      }));
      return;
    }

    const maxCount = Math.max(1, ...triggers.map((t) => Number(t.count || 0)));
    for (const trig of triggers) {
      const cnt = Number(trig.count || 0);
      const pct = Math.max(6, Math.round((cnt / maxCount) * 100));
      const fill = el("div", { className: "bar-fill" });
      fill.style.width = pct + "%";
      fill.style.background = "var(--red)";

      container.appendChild(
        el("div", { className: "ranked-item" }, [
          el("div", { className: "ranked-top" }, [
            el("span", { className: "ranked-name", textContent: trig.app || "Unknown" }),
            el("span", { className: "pill pill-play", textContent: cnt + "x" }),
          ]),
          el("div", {
            className: "ranked-meta",
            textContent: (trig.title || "(no title)") + (trig.category ? " · " + trig.category : ""),
          }),
          el("div", { className: "bar-track" }, [fill]),
        ])
      );
    }
  }

  function renderMlCard(ml) {
    const check = ml.selfCheck || {};
    $("ml-total-examples").textContent = String(Number(ml.totalExamples || 0));
    const counts = ml.activityCounts || {};
    $("ml-activity-counts").textContent = ACTIVITIES.filter((a) => counts[a.id] > 0)
      .map((a) => a.label + " " + counts[a.id])
      .join(" · ");
    $("ml-user-taught").textContent = String(Number(ml.knownWords || 0));
    $("ml-auto-learned").textContent = check.tested ? check.right + " of " + check.tested : "—";
    $("ml-auto-learned").title = "How many of your labels it guesses right when each one is hidden from it";

    const enabledToggle = $("ml-enabled-toggle");
    if (enabledToggle) enabledToggle.checked = ml.enabled !== false;

    const thrPct = Math.max(50, Math.min(95, Math.round(Number(ml.confidenceThreshold || 0.72) * 100)));
    const slider = $("ml-threshold-slider");
    if (slider) slider.value = String(thrPct);
    $("ml-threshold-val").textContent = thrPct + "%";

    const topTokens = ml.topTokens || {};
    renderWordChips($("ml-work-words"), topTokens.work || [], "chip-work", "No focus words learned yet.");
    renderWordChips($("ml-play-words"), topTokens.play || [], "chip-play", "No chill words learned yet.");
  }

  function renderWordChips(container, tokens, extraClass, emptyText) {
    clearNode(container);
    if (!tokens || tokens.length === 0) {
      container.appendChild(el("span", { className: "text-muted", textContent: emptyText }));
      return;
    }
    for (const item of tokens) {
      const tok = typeof item === "string" ? item : item.token;
      if (!tok) continue;
      container.appendChild(el("span", { className: "chip " + extraClass, textContent: tok }));
    }
  }

  function renderReviewQueue(queue) {
    const container = $("ml-queue-container");
    clearNode(container);

    const badge = $("nav-queue-badge");
    if (badge) {
      badge.textContent = String(queue.length);
      badge.classList.toggle("hidden", queue.length === 0);
    }

    if (!queue || queue.length === 0) {
      container.appendChild(el("div", {
        className: "empty-state",
        textContent: "All caught up! No uncertain or ambiguous window titles waiting for review.",
      }));
      return;
    }

    for (const item of queue) {
      // The percentage is how sure the model is of the group, not of the activity.
      const predText = item.predictedGroup
        ? "AI guess: " + (item.predictedActivityUnsure ? "maybe " : "") + labelText(item.predictedGroup, item.predictedActivity) +
          " (" + (item.predictedActivity ? groupLabel(item.predictedGroup) + " " : "") + Math.round((item.confidence || 0) * 100) + "%)" +
          ((item.because || []).length ? " from " + item.because.join(", ") : "")
        : "Current: " + labelText(item.group, item.activity);

      const teach = async (label, btn) => {
        btn.disabled = true;
        try {
          const res = await apiPost("/api/ml/teach", {
            app: item.app || "",
            title: item.title || "",
            label,
            relabelHistory: true,
          });
          const relab = Number(res.relabeled || 0);
          showToast(
            "Taught as " + labelText(label, label) + (relab > 0 ? " · updated " + relab + " past entries" : ""),
            "success"
          );
          await Promise.all([loadInsights(), loadOverview()]);
        } catch (err) {
          btn.disabled = false;
          showToast(err.message || "Failed to teach model", "error");
        }
      };

      const guess = item.predictedActivity || item.predictedGroup;
      const buttons = [...ACTIVITIES, { id: "neutral", group: "neutral", label: "Neutral" }].map((choice) => {
        const guessed = choice.id === guess;
        const btn = el("button", {
          type: "button",
          className: "btn btn-sm btn-" + choice.group + (guessed ? " btn-guess" : ""),
          title: guessed ? "The model's guess. Press to confirm" : null,
        }, [choice.label, guessed ? el("span", { className: "guess-tag", textContent: "AI guess" }) : null]);
        btn.addEventListener("click", () => teach(choice.id, btn));
        return btn;
      });

      container.appendChild(
        el("div", { className: "queue-item" }, [
          el("div", { className: "queue-info" }, [
            el("div", { className: "queue-title", textContent: item.title || "(no title)" }),
            el("div", {
              className: "queue-meta",
              textContent: (item.app || "Unknown") + " · " + fmtDuration(item.seconds || 0) + " · " + predText,
            }),
          ]),
          el("div", { className: "queue-actions" }, buttons),
        ])
      );
    }
  }

  // ---------- 2-Click Inline Confirmation (Safe, no window.confirm) ----------
  function bindTwoClickConfirm(btn, onConfirm) {
    if (!btn) return;
    const origText = btn.textContent;
    let timerId = null;

    const disarm = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
      delete btn.dataset.armed;
      btn.classList.remove("confirm-armed");
      btn.textContent = origText;
    };

    btn.addEventListener("click", async () => {
      if (btn.disabled) return;
      if (btn.dataset.armed !== "1") {
        btn.dataset.armed = "1";
        btn.classList.add("confirm-armed");
        btn.textContent = "Click again to confirm";
        timerId = window.setTimeout(disarm, 4000);
        return;
      }

      disarm();
      btn.disabled = true;
      try {
        await onConfirm();
      } finally {
        btn.disabled = false;
      }
    });
  }

  // ---------- View 3: Limits & Controls ----------
  const COACH_DEFAULTS = {
    focusMinutes: 50,
    breakMinutes: 10,
    nudgeEnabled: true,
    nudgeMinutes: 30,
    standEnabled: true,
    standMinutes: 60,
    soundEnabled: true,
    soundVolume: 60,
    soundVolumes: {},
    soundProfile: "gentle",
  };

  function coachSettings(cfg) {
    const coach = { ...COACH_DEFAULTS, ...((cfg && cfg.coach) || {}) };
    // The file can be edited by hand.
    coach.soundVolumes = Object.fromEntries(Object.entries(coach.soundVolumes || {}).filter(([, o]) => Number.isFinite(o?.volume)));
    return coach;
  }

  function renderLimitsView() {
    const cfg = state.config;
    if (!cfg) return;

    const mode = cfg.enforcementMode === "remind" ? "remind" : "enforce";
    $("mode-enforce-btn").classList.toggle("active", mode === "enforce");
    $("mode-remind-btn").classList.toggle("active", mode === "remind");

    // Focus Dwell Delay (Ignore brief pass-overs)
    const dwellVal = Number.isFinite(Number(cfg.minDwellSeconds))
      ? Math.max(0, Math.min(60, Math.round(Number(cfg.minDwellSeconds))))
      : 4;
    const dwellInput = $("dwell-seconds");
    if (dwellInput) dwellInput.value = String(dwellVal);

    // Privacy: Redact incognito / private window titles
    const redactInput = $("privacy-redact-private");
    if (redactInput) {
      redactInput.checked = cfg.privacy?.redactPrivateWindows !== false;
    }

    // Focus sessions and reminders
    const coach = coachSettings(cfg);
    $("coach-focus").value = String(coach.focusMinutes);
    $("coach-break").value = String(coach.breakMinutes);
    $("coach-nudge").value = String(coach.nudgeMinutes);
    $("coach-stand").value = String(coach.standMinutes);
    $("coach-nudge-enabled").checked = coach.nudgeEnabled;
    $("coach-stand-enabled").checked = coach.standEnabled;
    $("coach-nudge").disabled = !coach.nudgeEnabled;
    $("coach-stand").disabled = !coach.standEnabled;
    $("coach-sound-enabled").checked = coach.soundEnabled;
    $("coach-volume").disabled = !coach.soundEnabled;

    renderVolume();
    renderSounds();

    // Chill Bank
    const pb = cfg.playBank || {};
    $("pb-enabled").checked = pb.enabled !== false;
    $("pb-mode").value = pb.mode === "fixed" ? "fixed" : "ratio";
    $("pb-earn").value = String(pb.earnMinutesPerWorkHour ?? 20);
    $("pb-base").value = String(pb.dailyBasePlayMinutes ?? 15);
    $("pb-max").value = String(pb.dailyMaxPlayMinutes ?? 120);
    $("pb-fixed").value = String(pb.fixedDailyPlayMinutes ?? 60);

    // Study Keywords
    renderKeywordsList(cfg.studyKeywords || []);

    // Limit Rules
    renderRulesList(cfg.limits || []);
  }

  // The slider is for the output in use now; the others keep their own volume.
  function renderVolume() {
    if (!state.config) return;
    const coach = coachSettings(state.config);
    const output = state.sounds?.output;
    const volume = (output && coach.soundVolumes[output.id]?.volume) ?? coach.soundVolume;
    $("coach-volume").value = String(volume);
    $("coach-volume-val").textContent = volume + "%";
    $("coach-volume-label").textContent = output ? "Volume on " + output.name : "Volume";
    const others = Object.entries(coach.soundVolumes).filter(([id]) => id !== output?.id);
    $("coach-volume-hint").textContent = "Each output, such as speakers or headphones, keeps its own volume."
      + (others.length ? " Also saved: " + others.map(([, o]) => o.name + " " + o.volume + "%").join(", ") + "." : "");
  }

  // Drawn again when either the profiles or the settings arrive.
  function renderSounds() {
    if (!state.sounds || !state.config) return;
    const profiles = state.sounds.profiles || [];
    const saved = coachSettings(state.config).soundProfile;
    const known = profiles.some((p) => p.id === saved);
    const active = known ? saved : "gentle";

    const cards = $("sound-profiles");
    const hadFocus = cards.contains(document.activeElement);
    clearNode(cards);
    for (const p of profiles) {
      cards.appendChild(el("button", {
        type: "button",
        className: "mode-card" + (p.id === active ? " active" : ""),
        "aria-pressed": String(p.id === active),
        dataset: { profile: p.id },
      }, [
        el("div", { className: "mode-card-title", textContent: p.name || p.id }),
        el("div", { className: "mode-card-desc", textContent: p.description || (p.custom ? "Your own sounds" : "") }),
      ]));
    }
    if (hadFocus) cards.querySelector(".active")?.focus();

    const missing = $("sound-profile-missing");
    missing.classList.toggle("hidden", known);
    missing.textContent = "Your sound profile '" + saved + "' was not found, so the gentle sounds play.";

    const events = state.sounds.events || {};
    const hear = $("coach-sounds");
    clearNode(hear);
    for (const [id, label] of Object.entries(events)) {
      hear.appendChild(el("button", { type: "button", className: "btn btn-secondary btn-sm", dataset: { sound: id }, textContent: label }));
    }
    $("sound-file-names").textContent = Object.keys(events).join(", ");
  }

  function renderKeywordsList(keywords) {
    const container = $("keywords-list");
    clearNode(container);

    if (!keywords.length) {
      container.appendChild(el("span", { className: "text-muted", textContent: "No custom study keywords yet." }));
      return;
    }

    keywords.forEach((kw) => {
      const removeBtn = el("button", {
        type: "button",
        className: "chip-remove",
        title: "Remove keyword",
        textContent: "×",
      });
      removeBtn.addEventListener("click", () => {
        saveListItem({ list: "studyKeywords", op: "delete", key: kw, was: kw }, "Removed study keyword");
      });

      container.appendChild(
        el("span", { className: "chip chip-work" }, [
          document.createTextNode(kw),
          removeBtn,
        ])
      );
    });
  }

  // A group rule may still hold an older name, so it is shown in today's words.
  function rulePatternText(rule) {
    const pattern = String(rule.pattern || "");
    if (rule.matchType !== "group") return pattern;
    const word = pattern.trim().replace(/^\^|\$$/g, "").toLowerCase();
    const groups = { focus: "work", work: "work", productivity: "work", chill: "play", leisure: "play", play: "play", neutral: "neutral" };
    return activityInfo(word) || groups[word] ? labelText(groups[word], word) : pattern;
  }

  function renderRulesList(limits) {
    const container = $("rules-list");
    clearNode(container);

    if (!limits.length) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No limit rules configured yet." }));
      return;
    }

    limits.forEach((rule) => {
      const ruleKey = rule.id || rule.name;
      const enabledCheckbox = el("input", { type: "checkbox", checked: rule.enabled !== false });
      const modeSelect = el("select", { className: "input" }, [
        el("option", { value: "remind", textContent: "Remind" }),
        el("option", { value: "timer", textContent: "Timer" }),
        el("option", { value: "block", textContent: "Block" }),
      ]);
      modeSelect.value = rule.mode || "remind";

      const actionSelect = el("select", { className: "input" }, [
        el("option", { value: "close", textContent: "Close window" }),
        el("option", { value: "notify", textContent: "Only notify" }),
      ]);
      actionSelect.value = rule.action === "close" ? "close" : "notify";

      const minsInput = el("input", {
        type: "number",
        className: "input",
        min: "0",
        max: "1440",
        value: String(rule.dailyMinutes ?? 30),
      });

      const schedStart = el("input", {
        type: "time",
        className: "input",
        value: rule.schedule && rule.schedule.start ? rule.schedule.start : "",
      });

      const schedEnd = el("input", {
        type: "time",
        className: "input",
        value: rule.schedule && rule.schedule.end ? rule.schedule.end : "",
      });

      const usePbCheckbox = el("input", { type: "checkbox", checked: Boolean(rule.usePlayBank) });

      const readRow = () => ({
        enabled: enabledCheckbox.checked,
        mode: modeSelect.value,
        action: actionSelect.value,
        dailyMinutes: minsInput.value !== "" && minsInput.checkValidity()
          ? Number(minsInput.value)
          : Number(rule.dailyMinutes ?? 30),
        usePlayBank: usePbCheckbox.checked,
        schedule: schedStart.value && schedEnd.value
          ? {
              days: Array.isArray(rule.schedule?.days) ? rule.schedule.days : [1, 2, 3, 4, 5, 6, 7],
              start: schedStart.value,
              end: schedEnd.value,
            }
          : null,
      });
      const before = readRow();

      // Sends only the fields that differ from what this row first showed.
      const commitRule = () => {
        const set = Object.fromEntries(
          Object.entries(readRow()).filter(([field, value]) => JSON.stringify(value) !== JSON.stringify(before[field]))
        );
        if (Object.keys(set).length === 0) {
          showToast("Nothing changed in this rule");
          return;
        }
        saveListItem({ list: "limits", op: "update", key: ruleKey, was: rule, set }, "Updated rule: " + (rule.name || ruleKey));
      };

      enabledCheckbox.addEventListener("change", commitRule);
      modeSelect.addEventListener("change", commitRule);
      actionSelect.addEventListener("change", commitRule);
      usePbCheckbox.addEventListener("change", commitRule);

      const saveBtn = el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: "Save" });
      saveBtn.addEventListener("click", commitRule);

      const delBtn = el("button", { type: "button", className: "btn btn-danger-outline btn-sm", textContent: "Delete" });
      delBtn.addEventListener("click", () => {
        saveListItem({ list: "limits", op: "delete", key: ruleKey, was: rule }, "Deleted rule");
      });

      container.appendChild(
        el("div", { className: "rule-row" }, [
          el("div", { className: "rule-row-top" }, [
            el("div", { className: "rule-title-group" }, [
              el("label", { className: "switch-label" }, [
                enabledCheckbox,
                el("span", { className: "rule-name", textContent: rule.name || rule.id || "Rule" }),
              ]),
              el("span", {
                className: "rule-pattern",
                textContent: (rule.matchType || "match") + ": " + rulePatternText(rule),
              }),
            ]),
            el("div", { className: "queue-actions" }, [saveBtn, delBtn]),
          ]),
          el("div", { className: "rule-controls" }, [
            el("label", { className: "field" }, [el("span", { textContent: "Mode" }), modeSelect]),
            // A reminder never closes anything, so the choice only shows for the other modes.
            el("label", { className: "field" + (modeSelect.value === "remind" ? " hidden" : "") }, [
              el("span", { textContent: "At the Limit" }),
              actionSelect,
            ]),
            el("label", { className: "field" }, [el("span", { textContent: "Daily Mins" }), minsInput]),
            el("label", { className: "field" }, [el("span", { textContent: "Sched Start" }), schedStart]),
            el("label", { className: "field" }, [el("span", { textContent: "Sched End" }), schedEnd]),
            el("label", { className: "field checkbox-field" }, [usePbCheckbox, el("span", { textContent: "Use Chill Bank" })]),
          ]),
        ])
      );
    });
  }

  // ---------- View 4: Categories ----------
  function renderCategoriesView() {
    const cfg = state.config;
    if (!cfg) return;
    const container = $("categories-list");
    clearNode(container);

    const cats = [...(cfg.categories || [])];
    cats.sort((a, b) => Number(b.priority || 0) - Number(a.priority || 0));

    if (!cats.length) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No categories configured." }));
      return;
    }

    for (const c of cats) {
      const delBtn = el("button", { type: "button", className: "btn btn-danger-outline btn-sm", textContent: "Delete" });
      delBtn.addEventListener("click", () => {
        saveListItem({ list: "categories", op: "delete", key: c.id || c.name || "", was: c }, "Deleted category: " + (c.name || ""));
      });

      const ambigBadge = c.ambiguous
        ? el("span", { className: "pill pill-neutral", textContent: "Ambiguous (ML)" })
        : null;

      let activityField = null;
      if (ACTIVITIES.some((a) => a.group === c.group)) {
        const select = el("select", { className: "input" });
        fillActivitySelect(select, c.group, c.activity);
        select.addEventListener("change", () => {
          saveListItem(
            { list: "categories", op: "update", key: c.id || c.name || "", was: c, set: { activity: select.value || null } },
            "Updated category: " + (c.name || "")
          );
        });
        activityField = el("label", { className: "field cat-activity" }, [el("span", { textContent: "Activity" }), select]);
      }

      container.appendChild(
        el("div", { className: "cat-row" }, [
          el("div", { className: "cat-row-top" }, [
            el("div", { className: "rule-title-group" }, [
              el("span", { className: "rule-pattern", textContent: "P" + (c.priority ?? 0) }),
              el("span", { className: "rule-name", textContent: c.name || "Unnamed" }),
              el("span", { className: groupPillClass(c.group), textContent: groupLabel(c.group) }),
              ambigBadge,
            ]),
            el("div", { className: "cat-actions" }, [activityField, delBtn]),
          ]),
          el("div", { className: "cat-meta-grid" }, [
            el("div", { className: "field" }, [
              el("span", { textContent: "App Regex" }),
              el("div", { className: "regex-box", textContent: c.appRegex || "(any app)" }),
            ]),
            el("div", { className: "field" }, [
              el("span", { textContent: "Title Regex" }),
              el("div", { className: "regex-box", textContent: c.titleRegex || "(any title)" }),
            ]),
          ]),
        ])
      );
    }
  }

  // ---------- Event Wiring ----------
  function switchView(viewName) {
    if (!VIEW_META[viewName]) return;
    state.view = viewName;

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === "view-" + viewName);
    });

    $("view-title").textContent = VIEW_META[viewName].title;
    $("view-subtitle").textContent = VIEW_META[viewName].subtitle;

    const showRange = viewName === "overview" || viewName === "insights";
    $("range-switcher").classList.toggle("hidden", !showRange);
  }

  function wireEvents() {
    // Sidebar navigation
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    // Range switcher
    document.querySelectorAll("#range-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextRange = btn.dataset.range;
        if (!nextRange || nextRange === state.range) return;
        state.range = nextRange;
        document.querySelectorAll("#range-switcher .seg-btn").forEach((b) => {
          b.classList.toggle("active", b.dataset.range === nextRange);
        });
        Promise.all([loadOverview(), loadInsights(), loadCoach()]).catch((err) => {
          showToast(err.message || "Failed to refresh range", "error");
        });
      });
    });

    // Global refresh
    $("btn-refresh").addEventListener("click", () => {
      refreshAll().then(() => showToast("Dashboard refreshed", "success"));
    });

    // Top Apps vs Top Titles switcher + search
    document.querySelectorAll("#top-list-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.topListMode = btn.dataset.toplist || "apps";
        document.querySelectorAll("#top-list-switcher .seg-btn").forEach((b) => {
          b.classList.toggle("active", b.dataset.toplist === state.topListMode);
        });
        renderTopList();
      });
    });

    $("top-search-input").addEventListener("input", (evt) => {
      state.topSearch = evt.target.value || "";
      renderTopList();
    });

    // ML Settings: each control sends only its own setting
    const saveMlSetting = async (changed) => {
      try {
        await apiPost("/api/ml/settings", changed);
        showToast("ML settings saved", "success");
      } catch (err) {
        showToast(err.message || "Failed to update ML settings", "error");
        await loadInsights().catch(() => {});
      }
    };

    $("ml-enabled-toggle").addEventListener("change", (evt) => saveMlSetting({ enabled: evt.target.checked }));
    $("ml-threshold-slider").addEventListener("input", (evt) => {
      $("ml-threshold-val").textContent = evt.target.value + "%";
    });
    $("ml-threshold-slider").addEventListener("change", (evt) => {
      saveMlSetting({ confidenceThreshold: Number(evt.target.value) / 100 });
    });

    // ML Reset (2-click inline confirmation)
    bindTwoClickConfirm($("btn-ml-reset"), async () => {
      try {
        await apiPost("/api/ml/reset", {});
        showToast("Personal ML model reset", "success");
        await Promise.all([loadInsights(), loadOverview()]);
      } catch (err) {
        showToast(err.message || "Failed to reset ML model", "error");
      }
    });

    // Clear Data controls (2-click inline confirmation)
    const clearLabels = {
      today: "Cleared today's activity history",
      history: "Cleared all activity history",
      model: "Reset Personal ML model",
      all: "Cleared all activity history and reset AI model",
    };

    document.querySelectorAll("[data-clear-target]").forEach((btn) => {
      const target = btn.dataset.clearTarget;
      bindTwoClickConfirm(btn, async () => {
        try {
          await apiPost("/api/data/clear", { target });
          showToast(clearLabels[target] || "Data cleared", "success");
          await Promise.all([loadOverview(), loadInsights(), loadCoach()]);
        } catch (err) {
          showToast(err.message || "Failed to clear data", "error");
        }
      });
    });

    // ML Live Sandbox
    $("ml-sandbox-form").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      const app = $("ml-test-app").value.trim();
      const title = $("ml-test-title").value.trim();
      if (!app && !title) {
        showToast("Enter an app or window title to test", "error");
        return;
      }
      try {
        const res = await apiPost("/api/ml/test", { app, title });
        const box = $("ml-sandbox-result");
        clearNode(box);
        box.appendChild(labelPill(res.group, res.activity));
        box.appendChild(el("strong", { textContent: res.category || "Uncategorized" }));
        box.appendChild(el("span", { className: "text-muted", textContent: "Source: " + (res.source || "rule") }));
        if (res.mlGroup) {
          const confPct = Math.round(Number(res.confidence || 0) * 100);
          box.appendChild(el("span", {
            className: "text-accent",
            textContent: "ML: " + groupLabel(res.mlGroup) + " (" + confPct + "%)",
          }));
        }
        if (res.activity && res.activityUnsure) {
          const pair = ACTIVITIES.filter((a) => a.group === res.group).map((a) => a.label);
          box.appendChild(el("span", { className: "text-muted", textContent: "Not sure if " + pair.join(" or ") }));
        }
        box.classList.remove("hidden");
      } catch (err) {
        showToast(err.message || "Classifier test failed", "error");
      }
    });

    // Refresh Review Queue
    $("btn-refresh-queue").addEventListener("click", () => {
      loadInsights().then(() => showToast("Review queue refreshed", "success")).catch((err) => {
        showToast(err.message || "Failed to refresh queue", "error");
      });
    });

    // Global Enforcement Mode buttons
    ["mode-enforce-btn", "mode-remind-btn"].forEach((id) => {
      $(id).addEventListener("click", () => {
        if (!state.config) return;
        const mode = $(id).dataset.mode === "remind" ? "remind" : "enforce";
        const next = structuredClone(state.config);
        next.enforcementMode = mode;
        saveConfigAndReload(next, "Enforcement mode: " + (mode === "remind" ? "Reminders Only" : "Enforce Blocks"));
      });
    });

    // Focus Dwell Delay form
    $("dwell-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      if (!state.config) return;
      const raw = Number($("dwell-seconds").value);
      const clamped = Number.isFinite(raw) ? Math.max(0, Math.min(60, Math.round(raw))) : 4;
      const next = structuredClone(state.config);
      next.minDwellSeconds = clamped;
      saveConfigAndReload(next, "Pass-over delay saved (" + clamped + "s)");
    });

    // Privacy: Redact incognito / private window titles toggle
    $("privacy-redact-private").addEventListener("change", (evt) => {
      if (!state.config) return;
      const checked = Boolean(evt.target.checked);
      const next = structuredClone(state.config);
      next.privacy = { ...(next.privacy || {}), redactPrivateWindows: checked };
      saveConfigAndReload(
        next,
        checked ? "Private window redaction enabled" : "Private window redaction disabled"
      );
    });

    // Study Keywords form
    $("keyword-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      if (!state.config) return;
      const input = $("keyword-input");
      const kw = input.value.trim();
      if (!kw) return;
      saveListItem({ list: "studyKeywords", op: "add", item: kw }, "Added study keyword: " + kw).then((saved) => {
        if (saved) input.value = "";
      });
    });

    // Focus sessions and reminders form + toggles
    const submitCoach = (soundProfile) => {
      if (!state.config) return;
      const next = structuredClone(state.config);
      const saved = coachSettings(next);
      // A toggle saves at once, so a half-typed number keeps its saved value.
      const minutes = (id, key) => ($(id).checkValidity() ? Number($(id).value) : saved[key]);
      next.coach = {
        ...saved,
        focusMinutes: minutes("coach-focus", "focusMinutes"),
        breakMinutes: minutes("coach-break", "breakMinutes"),
        nudgeEnabled: $("coach-nudge-enabled").checked,
        nudgeMinutes: minutes("coach-nudge", "nudgeMinutes"),
        standEnabled: $("coach-stand-enabled").checked,
        standMinutes: minutes("coach-stand", "standMinutes"),
        soundEnabled: $("coach-sound-enabled").checked,
        soundProfile: soundProfile || saved.soundProfile,
      };
      saveConfigAndReload(next, soundProfile ? "Sound profile saved" : "Focus session settings saved");
    };

    $("coach-nudge-enabled").addEventListener("change", () => submitCoach());
    $("coach-stand-enabled").addEventListener("change", () => submitCoach());
    $("coach-sound-enabled").addEventListener("change", () => submitCoach());
    $("coach-volume").addEventListener("change", async (evt) => {
      const volume = Number(evt.target.value);
      // Saved for the output in use now, which may have changed during the drag.
      const sounds = await apiGet("/api/sounds").catch(() => state.sounds);
      const output = sounds?.output;
      if (state.sounds) state.sounds.output = output;
      postConfig(
        { changes: { coach: output ? { soundVolumes: { [output.id]: { name: output.name, volume } } } : { soundVolume: volume } } },
        output ? "Volume saved for " + output.name : "Volume saved",
      );
    });
    const soundCard = $("coach-volume").closest(".subcard");
    for (const [target, type] of [[window, "focus"], [soundCard, "pointerenter"], [soundCard, "focusin"]]) {
      target.addEventListener(type, () => checkSoundOutput().catch(() => {}));
    }
    $("coach-volume").addEventListener("input", (evt) => {
      $("coach-volume-val").textContent = evt.target.value + "%";
    });
    $("sound-profiles").addEventListener("click", (evt) => {
      const card = evt.target.closest("[data-profile]");
      if (card && card.dataset.profile !== coachSettings(state.config).soundProfile) submitCoach(card.dataset.profile);
    });
    $("coach-sounds").addEventListener("click", async (evt) => {
      const btn = evt.target.closest("[data-sound]");
      if (!btn) return;
      try {
        await checkSoundOutput();
        const res = await apiPost("/api/sound", {
          name: btn.dataset.sound,
          volume: Number($("coach-volume").value),
          profile: $("sound-profiles").querySelector(".active")?.dataset.profile,
        });
        if (!res.ok) showToast("No sound player found (pw-play or paplay)", "error");
      } catch (err) {
        showToast(err.message || "Could not play the sound", "error");
      }
    });
    $("coach-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      submitCoach();
    });

    // Chill Bank form + toggle
    const submitPlayBank = () => {
      if (!state.config) return;
      const next = structuredClone(state.config);
      next.playBank = {
        enabled: $("pb-enabled").checked,
        mode: $("pb-mode").value === "fixed" ? "fixed" : "ratio",
        earnMinutesPerWorkHour: Math.max(0, Number($("pb-earn").value) || 0),
        dailyBasePlayMinutes: Math.max(0, Number($("pb-base").value) || 0),
        dailyMaxPlayMinutes: Math.max(0, Number($("pb-max").value) || 0),
        fixedDailyPlayMinutes: Math.max(0, Number($("pb-fixed").value) || 0),
      };
      saveConfigAndReload(next, "Chill Bank settings saved");
    };

    $("pb-enabled").addEventListener("change", submitPlayBank);
    $("playbank-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      submitPlayBank();
    });

    // Add Rule toggle & submit
    $("btn-toggle-add-rule").addEventListener("click", () => {
      $("add-rule-form").classList.toggle("hidden");
    });
    const patternHints = { category: "e.g. ^Chill > Video$", app: "e.g. ^steam$", title: "e.g. youtube", group: "e.g. playing" };
    const syncNewRuleForm = () => {
      $("new-rule-pattern").placeholder = patternHints[$("new-rule-match-type").value] || "";
      $("new-rule-group-hint").classList.toggle("hidden", $("new-rule-match-type").value !== "group");
      $("new-rule-action-field").classList.toggle("hidden", $("new-rule-mode").value === "remind");
    };
    $("new-rule-match-type").addEventListener("change", syncNewRuleForm);
    $("new-rule-mode").addEventListener("change", syncNewRuleForm);
    $("btn-cancel-add-rule").addEventListener("click", () => {
      $("add-rule-form").classList.add("hidden");
    });
    $("add-rule-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      if (!state.config) return;
      const name = $("new-rule-name").value.trim();
      const pattern = $("new-rule-pattern").value.trim();
      if (!name || !pattern) return;

      const mode = $("new-rule-mode").value;
      const start = $("new-rule-start").value;
      const end = $("new-rule-end").value;
      const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "rule";

      const rule = {
        id: slug + "-" + Date.now().toString(36).slice(-4),
        name,
        enabled: true,
        matchType: $("new-rule-match-type").value,
        pattern,
        mode,
        dailyMinutes: Math.max(0, Number($("new-rule-minutes").value) || 0),
        usePlayBank: $("new-rule-playbank").checked,
        schedule: start && end ? { days: [1, 2, 3, 4, 5, 6, 7], start, end } : null,
        // Kept for a reminder too: it takes effect if the rule becomes a timer or block.
        action: $("new-rule-action").value === "notify" ? "notify" : "close",
      };

      saveListItem({ list: "limits", op: "add", item: rule }, "Created rule: " + name).then((saved) => {
        if (!saved) return;
        $("add-rule-form").reset();
        syncNewRuleForm();
        $("add-rule-form").classList.add("hidden");
      });
    });

    // Add Category toggle & submit
    const syncNewCategoryForm = () => {
      const group = $("new-cat-group").value;
      fillActivitySelect($("new-cat-activity"), group, $("new-cat-activity").value);
      $("new-cat-activity-field").classList.toggle("hidden", !ACTIVITIES.some((a) => a.group === group));
    };
    $("new-cat-group").addEventListener("change", syncNewCategoryForm);
    syncNewCategoryForm();
    $("btn-toggle-add-cat").addEventListener("click", () => {
      $("add-cat-form").classList.toggle("hidden");
    });
    $("btn-cancel-add-cat").addEventListener("click", () => {
      $("add-cat-form").classList.add("hidden");
    });
    $("add-cat-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      if (!state.config) return;
      const name = $("new-cat-name").value.trim();
      if (!name) return;

      const cat = {
        name,
        group: $("new-cat-group").value,
        priority: Number($("new-cat-priority").value) || 50,
        appRegex: $("new-cat-app-regex").value.trim(),
        titleRegex: $("new-cat-title-regex").value.trim(),
        ambiguous: $("new-cat-ambiguous").checked,
      };
      if ($("new-cat-activity").value) cat.activity = $("new-cat-activity").value;

      saveListItem({ list: "categories", op: "add", item: cat }, "Created category: " + name).then((saved) => {
        if (!saved) return;
        $("add-cat-form").reset();
        syncNewCategoryForm();
        $("add-cat-form").classList.add("hidden");
      });
    });
  }

  // ---------- Bootstrap ----------
  async function init() {
    wireEvents();
    await loadTheme();
    startHeartbeat();
    await refreshAll();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
