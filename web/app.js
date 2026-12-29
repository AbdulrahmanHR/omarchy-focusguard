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
      subtitle: "Focus patterns, distraction triggers, and local self-training classifier",
    },
    limits: {
      title: "Limits & Controls",
      subtitle: "Enforcement mode, Play Bank, study keywords, and limit rules",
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
    config: null,
    heartbeatTimer: null,
  };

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
    if (g === "work" || g === "productivity") return "Productivity";
    if (g === "play") return "Play";
    if (g === "afk") return "AFK";
    return "Neutral";
  }

  function groupColorVar(group) {
    const g = String(group || "neutral").toLowerCase();
    if (g === "work" || g === "productivity") return "var(--green)";
    if (g === "play") return "var(--red)";
    if (g === "afk") return "color-mix(in srgb, var(--muted) 40%, transparent)";
    return "var(--accent)";
  }

  function groupPillClass(group) {
    const g = String(group || "neutral").toLowerCase();
    if (g === "work" || g === "productivity") return "pill pill-work";
    if (g === "play") return "pill pill-play";
    return "pill pill-neutral";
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
    }, 3200);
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
      const keys = ["bg", "surface", "fg", "muted", "accent", "green", "red", "yellow"];
      for (const k of keys) {
        if (typeof theme[k] === "string" && theme[k].trim()) {
          rootStyle.setProperty("--" + k, theme[k].trim());
        }
      }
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

  async function loadInsights() {
    const days = state.range === "month" ? 30 : state.range === "week" ? 7 : 14;
    const data = await apiGet("/api/insights?days=" + days);
    state.insights = data;
    renderInsights();
    renderStreakKpi();
  }

  async function loadConfig() {
    const cfg = await apiGet("/api/config");
    state.config = cfg;
    renderLimitsView();
    renderCategoriesView();
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadInsights(), loadConfig()]);
    } catch (err) {
      showToast(err.message || "Failed to load dashboard data", "error");
    }
  }

  async function saveConfigAndReload(nextCfg, successMsg) {
    try {
      await apiPost("/api/config", nextCfg);
      state.config = nextCfg;
      renderLimitsView();
      renderCategoriesView();
      showToast(successMsg || "Configuration saved", "success");
    } catch (err) {
      showToast(err.message || "Failed to save configuration", "error");
      await loadConfig().catch(() => {});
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
      $("kpi-streak-sub").textContent = "Uninterrupted productivity";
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
    $("kpi-pct-sub").textContent = focusTotal > 0 ? fmtDuration(focusTotal) + " Work + Play" : "No tracked focus yet";

    const pb = data.playBank || {};
    if (pb.enabled === false) {
      $("kpi-playbank").textContent = "Off";
      $("kpi-playbank-sub").textContent = "Play Bank disabled";
    } else {
      $("kpi-playbank").textContent = fmtDuration(pb.remainingSec || 0);
      $("kpi-playbank-sub").textContent = "Earned " + fmtDuration(pb.earnedSec || 0) + " today";
    }

    renderStreakKpi();
    renderTimeline(data.timeline || [], data.date);
    renderDailyTrend(data.daily || []);
    renderDonut(data.categories || []);
    renderTopList();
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

      const appName = sp.isAfk ? "Away (AFK)" : (sp.app || "Unknown App");
      const titleText = sp.isAfk ? "Idle / Away" : (sp.title || "(no title)");
      const catText = sp.isAfk ? "AFK" : (sp.category || "Uncategorized");
      const rangeText = fmtClock(s) + " – " + fmtClock(e) + " (" + fmtDuration(e - s) + ")";

      rect.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, appName, [
          titleText,
          "Category: " + catText + " · " + groupLabel(grp),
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

  function renderDailyTrend(daily) {
    const container = $("trend-container");
    clearNode(container);

    const series = Array.isArray(daily) ? daily : [];
    const titleEl = $("trend-title");
    if (titleEl) {
      titleEl.textContent = "Daily Trend (" + series.length + " Days · Productivity vs Play)";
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
          "Productivity: " + fmtDuration(workSec) + " (" + pct + "%)",
          "Play: " + fmtDuration(playSec),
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

    const palette = [
      "var(--green)",
      "var(--accent)",
      "var(--red)",
      "var(--yellow)",
      "color-mix(in srgb, var(--green) 65%, var(--accent))",
      "color-mix(in srgb, var(--red) 65%, var(--yellow))",
      "color-mix(in srgb, var(--accent) 65%, var(--fg))",
      "var(--muted)",
    ];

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
    list.forEach((cat, idx) => {
      const sec = Number(cat.seconds || 0);
      const frac = sec / total;
      const dashLen = frac * circ;
      const color = idx < 4 && cat.group
        ? (cat.group === "work" ? palette[idx % 2 === 0 ? 0 : 4] : cat.group === "play" ? palette[idx % 2 === 0 ? 2 : 5] : palette[1])
        : palette[idx % palette.length];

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
          const hay = [item.app, item.title, item.category].filter(Boolean).join(" ").toLowerCase();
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
      fill.style.background = groupColorVar(item.group);

      container.appendChild(
        el("div", { className: "ranked-item" }, [
          el("div", { className: "ranked-top" }, [
            el("span", { className: "ranked-name", textContent: primary, title: primary }),
            el("span", { className: groupPillClass(item.group), textContent: groupLabel(item.group) }),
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
        cell.style.opacity = "0.65";
      }

      cell.addEventListener("mouseenter", (evt) => {
        showTooltip(evt, String(hour).padStart(2, "0") + ":00 – " + String((hour + 1) % 24).padStart(2, "0") + ":00", [
          "Productivity: " + fmtDuration(workSec) + " (" + (hasData ? pct + "%" : "no data") + ")",
          "Play: " + fmtDuration(playSec),
        ]);
      });
      cell.addEventListener("mousemove", moveTooltip);
      cell.addEventListener("mouseleave", hideTooltip);

      container.appendChild(cell);
    }
  }

  function renderTriggers(triggers) {
    const container = $("triggers-container");
    clearNode(container);

    if (!triggers || triggers.length === 0) {
      container.appendChild(el("div", {
        className: "empty-state",
        textContent: "No work → play distraction triggers detected yet.",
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
    const total = Number(ml.totalExamples || 0);
    const userEx = Number(ml.userExamples || 0);
    const autoEx = Math.max(0, total - userEx);

    $("ml-total-examples").textContent = String(total);
    $("ml-user-taught").textContent = String(userEx);
    $("ml-auto-learned").textContent = String(autoEx);

    const enabledToggle = $("ml-enabled-toggle");
    if (enabledToggle) enabledToggle.checked = ml.enabled !== false;

    const thrPct = Math.max(50, Math.min(95, Math.round(Number(ml.confidenceThreshold || 0.72) * 100)));
    const slider = $("ml-threshold-slider");
    if (slider) slider.value = String(thrPct);
    $("ml-threshold-val").textContent = thrPct + "%";

    const topTokens = ml.topTokens || {};
    renderWordChips($("ml-work-words"), topTokens.work || [], "chip-work", "No productivity words learned yet.");
    renderWordChips($("ml-play-words"), topTokens.play || [], "chip-play", "No play words learned yet.");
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
      const predText = item.predictedGroup
        ? "ML guess: " + groupLabel(item.predictedGroup) + " (" + Math.round((item.confidence || 0) * 100) + "%)"
        : "Current: " + groupLabel(item.group);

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
            "Taught as " + groupLabel(label) + (relab > 0 ? " · relabeled " + relab + " spans" : ""),
            "success"
          );
          await Promise.all([loadInsights(), loadOverview()]);
        } catch (err) {
          btn.disabled = false;
          showToast(err.message || "Failed to teach model", "error");
        }
      };

      const btnWork = el("button", { type: "button", className: "btn btn-sm btn-work", textContent: "Productivity" });
      const btnPlay = el("button", { type: "button", className: "btn btn-sm btn-play", textContent: "Play" });
      const btnNeutral = el("button", { type: "button", className: "btn btn-sm btn-neutral", textContent: "Neutral" });

      btnWork.addEventListener("click", () => teach("work", btnWork));
      btnPlay.addEventListener("click", () => teach("play", btnPlay));
      btnNeutral.addEventListener("click", () => teach("neutral", btnNeutral));

      container.appendChild(
        el("div", { className: "queue-item" }, [
          el("div", { className: "queue-info" }, [
            el("div", { className: "queue-title", textContent: item.title || "(no title)" }),
            el("div", {
              className: "queue-meta",
              textContent: (item.app || "Unknown") + " · " + fmtDuration(item.seconds || 0) + " · " + predText,
            }),
          ]),
          el("div", { className: "queue-actions" }, [btnWork, btnPlay, btnNeutral]),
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

    // Play Bank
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

  function renderKeywordsList(keywords) {
    const container = $("keywords-list");
    clearNode(container);

    if (!keywords.length) {
      container.appendChild(el("span", { className: "text-muted", textContent: "No custom study keywords yet." }));
      return;
    }

    keywords.forEach((kw, idx) => {
      const removeBtn = el("button", {
        type: "button",
        className: "chip-remove",
        title: "Remove keyword",
        textContent: "×",
      });
      removeBtn.addEventListener("click", () => {
        const next = structuredClone(state.config);
        next.studyKeywords.splice(idx, 1);
        saveConfigAndReload(next, "Removed study keyword");
      });

      container.appendChild(
        el("span", { className: "chip chip-work" }, [
          document.createTextNode(kw),
          removeBtn,
        ])
      );
    });
  }

  function renderRulesList(limits) {
    const container = $("rules-list");
    clearNode(container);

    if (!limits.length) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No limit rules configured yet." }));
      return;
    }

    limits.forEach((rule, idx) => {
      const enabledCheckbox = el("input", { type: "checkbox", checked: rule.enabled !== false });
      const modeSelect = el("select", { className: "input" }, [
        el("option", { value: "remind", textContent: "Remind" }),
        el("option", { value: "timer", textContent: "Timer" }),
        el("option", { value: "block", textContent: "Block" }),
      ]);
      modeSelect.value = rule.mode || "remind";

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

      const commitRule = () => {
        const next = structuredClone(state.config);
        const target = next.limits[idx];
        target.enabled = enabledCheckbox.checked;
        target.mode = modeSelect.value;
        target.dailyMinutes = Math.max(0, Number(minsInput.value) || 0);
        target.usePlayBank = usePbCheckbox.checked;
        target.action = target.mode === "remind" ? "notify" : (target.action || "close");
        if (schedStart.value && schedEnd.value) {
          const prevDays = target.schedule && Array.isArray(target.schedule.days)
            ? target.schedule.days
            : [1, 2, 3, 4, 5, 6, 7];
          target.schedule = { days: prevDays, start: schedStart.value, end: schedEnd.value };
        } else {
          target.schedule = null;
        }
        saveConfigAndReload(next, "Updated rule: " + (target.name || target.id));
      };

      enabledCheckbox.addEventListener("change", commitRule);
      modeSelect.addEventListener("change", commitRule);
      usePbCheckbox.addEventListener("change", commitRule);

      const saveBtn = el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: "Save" });
      saveBtn.addEventListener("click", commitRule);

      const delBtn = el("button", { type: "button", className: "btn btn-danger-outline btn-sm", textContent: "Delete" });
      delBtn.addEventListener("click", () => {
        const next = structuredClone(state.config);
        next.limits.splice(idx, 1);
        saveConfigAndReload(next, "Deleted rule");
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
                textContent: (rule.matchType || "match") + ": " + (rule.pattern || ""),
              }),
            ]),
            el("div", { className: "queue-actions" }, [saveBtn, delBtn]),
          ]),
          el("div", { className: "rule-controls" }, [
            el("label", { className: "field" }, [el("span", { textContent: "Mode" }), modeSelect]),
            el("label", { className: "field" }, [el("span", { textContent: "Daily Mins" }), minsInput]),
            el("label", { className: "field" }, [el("span", { textContent: "Sched Start" }), schedStart]),
            el("label", { className: "field" }, [el("span", { textContent: "Sched End" }), schedEnd]),
            el("label", { className: "field checkbox-field" }, [usePbCheckbox, el("span", { textContent: "Use Play Bank" })]),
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

    const cats = (cfg.categories || []).map((c, origIndex) => ({ c, origIndex }));
    cats.sort((a, b) => Number(b.c.priority || 0) - Number(a.c.priority || 0));

    if (!cats.length) {
      container.appendChild(el("div", { className: "empty-state", textContent: "No categories configured." }));
      return;
    }

    for (const { c, origIndex } of cats) {
      const delBtn = el("button", { type: "button", className: "btn btn-danger-outline btn-sm", textContent: "Delete" });
      delBtn.addEventListener("click", () => {
        const next = structuredClone(state.config);
        next.categories.splice(origIndex, 1);
        saveConfigAndReload(next, "Deleted category: " + (c.name || ""));
      });

      const ambigBadge = c.ambiguous
        ? el("span", { className: "pill pill-neutral", textContent: "Ambiguous (ML)" })
        : null;

      container.appendChild(
        el("div", { className: "cat-row" }, [
          el("div", { className: "cat-row-top" }, [
            el("div", { className: "rule-title-group" }, [
              el("span", { className: "rule-pattern", textContent: "P" + (c.priority ?? 0) }),
              el("span", { className: "rule-name", textContent: c.name || "Unnamed" }),
              el("span", { className: groupPillClass(c.group), textContent: groupLabel(c.group) }),
              ambigBadge,
            ]),
            delBtn,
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
        Promise.all([loadOverview(), loadInsights()]).catch((err) => {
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

    // ML Settings: Enable/Disable toggle & Confidence threshold
    const saveMlSettings = async () => {
      const enabled = $("ml-enabled-toggle").checked;
      const pct = Number($("ml-threshold-slider").value || 75);
      $("ml-threshold-val").textContent = pct + "%";
      try {
        await apiPost("/api/ml/settings", {
          enabled,
          confidenceThreshold: Number((pct / 100).toFixed(2)),
        });
        showToast("ML settings saved", "success");
      } catch (err) {
        showToast(err.message || "Failed to update ML settings", "error");
      }
    };

    $("ml-enabled-toggle").addEventListener("change", saveMlSettings);
    $("ml-threshold-slider").addEventListener("input", (evt) => {
      $("ml-threshold-val").textContent = evt.target.value + "%";
    });
    $("ml-threshold-slider").addEventListener("change", saveMlSettings);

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
          await Promise.all([loadOverview(), loadInsights()]);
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
        box.appendChild(el("span", { className: groupPillClass(res.group), textContent: groupLabel(res.group) }));
        box.appendChild(el("strong", { textContent: res.category || "Uncategorized" }));
        box.appendChild(el("span", { className: "text-muted", textContent: "Source: " + (res.source || "rule") }));
        if (res.mlGroup) {
          const confPct = Math.round(Number(res.confidence || 0) * 100);
          box.appendChild(el("span", {
            className: "text-accent",
            textContent: "ML: " + groupLabel(res.mlGroup) + " (" + confPct + "%)",
          }));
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
      const next = structuredClone(state.config);
      if (!Array.isArray(next.studyKeywords)) next.studyKeywords = [];
      if (next.studyKeywords.some((k) => k.toLowerCase() === kw.toLowerCase())) {
        showToast("Keyword already exists", "error");
        return;
      }
      next.studyKeywords.push(kw);
      input.value = "";
      saveConfigAndReload(next, "Added study keyword: " + kw);
    });

    // Play Bank form + toggle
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
      saveConfigAndReload(next, "Play Bank settings saved");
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
        action: mode === "remind" ? "notify" : "close",
      };

      const next = structuredClone(state.config);
      if (!Array.isArray(next.limits)) next.limits = [];
      next.limits.push(rule);
      $("add-rule-form").reset();
      $("add-rule-form").classList.add("hidden");
      saveConfigAndReload(next, "Created rule: " + name);
    });

    // Add Category toggle & submit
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

      const next = structuredClone(state.config);
      if (!Array.isArray(next.categories)) next.categories = [];
      next.categories.push(cat);
      $("add-cat-form").reset();
      $("add-cat-form").classList.add("hidden");
      saveConfigAndReload(next, "Created category: " + name);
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
