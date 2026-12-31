.pragma library

var service = null
var listeners = []

function setService(instance) {
  service = instance
  var copy = listeners.slice()
  for (var i = 0; i < copy.length; i++) {
    try { copy[i](instance) } catch (e) {}
  }
}

function subscribe(fn) {
  if (listeners.indexOf(fn) === -1) listeners.push(fn)
  return service
}

function unsubscribe(fn) {
  var idx = listeners.indexOf(fn)
  if (idx !== -1) listeners.splice(idx, 1)
}

// The icons there are, as BAR_ICONS in bin/focusguard_core.py. Anything else is the first.
var BAR_ICONS = ["peak", "badge"]

function barIcon(name) {
  return BAR_ICONS.indexOf(name) < 0 ? BAR_ICONS[0] : name
}

// The one that config.json asks for, from the text of the file.
function barIconIn(text) {
  try {
    return barIcon(JSON.parse(text).barIcon)
  } catch (e) {
    return BAR_ICONS[0]
  }
}

// The built-in activities, in the order the popup shows its groups. The same
// ids and groups as ACTIVITIES in bin/focusguard_core.py. The daemon says which
// ones the user kept, renamed, or added.
var activityRows = [
  { group: "work", ids: ["coding", "writing", "studying", "working"] },
  { group: "play", ids: ["playing", "watching", "browsing"] },
  { group: "neutral", ids: ["messaging", "worship", "errands"] }
]

function builtinActivities() {
  var list = []
  activityRows.forEach(function(row) {
    row.ids.forEach(function(id) { list.push({ id: id, group: row.group, label: null }) })
  })
  return list
}

// The daemon's list without what cannot be shown; the built-in ones if nothing
// is left. No label means the popup's own word for it.
function cleanActivities(list) {
  var groups = activityRows.map(function(row) { return row.group })
  var seen = []
  var clean = []
  for (var i = 0; Array.isArray(list) && i < list.length; i++) {
    var item = list[i]
    if (!item || typeof item.id !== "string" || item.id === "" || seen.indexOf(item.id) >= 0) continue
    if (groups.indexOf(item.group) < 0) continue
    seen.push(item.id)
    clean.push({ id: item.id, group: item.group, label: typeof item.label === "string" && item.label !== "" ? item.label : null })
  }
  return clean.length > 0 ? clean : builtinActivities()
}

// The buttons of each group, broken into lines of `cells` cells. cellsFor says
// how many a button needs. A group without buttons is left out.
function activityLines(activities, cells, cellsFor) {
  return activityRows.map(function(row) {
    var lines = []
    var used = cells
    activities.forEach(function(activity) {
      if (activity.group !== row.group) return
      var span = Math.max(1, Math.min(cells, cellsFor(activity)))
      if (used + span > cells) {
        lines.push([])
        used = 0
      }
      lines[lines.length - 1].push({ id: activity.id, cell: used, span: span })
      used += span
    })
    return { group: row.group, lines: lines }
  }).filter(function(row) { return row.lines.length > 0 })
}

// The button nearest to this one on the line above (dy -1) or below (1), or ""
// when there is no such line.
function activityBeside(rows, id, dy) {
  var lines = rows.reduce(function(all, row) { return all.concat(row.lines) }, [])
  for (var i = 0; i < lines.length; i++) {
    var from = lines[i].filter(function(button) { return button.id === id })[0]
    if (!from) continue
    var next = lines[i + dy] || []
    var best = ""
    var bestGap = Infinity
    next.forEach(function(button) {
      var gap = Math.abs((button.cell + button.span / 2) - (from.cell + from.span / 2))
      if (gap >= bestGap) return
      best = button.id
      bestGap = gap
    })
    return best
  }
  return ""
}

function formatDuration(seconds) {
  var s = Number(seconds)
  if (!isFinite(s) || s <= 0) return "0m"
  if (s < 60) return "<1m"
  var totalMin = Math.floor(s / 60)
  var hours = Math.floor(totalMin / 60)
  var mins = totalMin % 60
  if (hours <= 0) return mins + "m"
  if (mins <= 0) return hours + "h"
  return hours + "h " + mins + "m"
}

function neutralizeMarkup(text) {
  if (text === null || text === undefined) return ""
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
}

function safePercent(part, total) {
  var p = Number(part)
  var t = Number(total)
  if (!isFinite(p) || !isFinite(t) || t <= 0 || p <= 0) return 0
  var pct = Math.round((p / t) * 100)
  if (pct < 0) return 0
  if (pct > 100) return 100
  return pct
}

// The name to show for a window's app id. Exact desktop-entry matches only: a
// guess can name the wrong app.
function appLabel(appId, entries) {
  var id = String(appId || "").trim()
  if (id === "") return ""
  // Browser web apps: "brave-web.whatsapp.com__-Default". Their launchers may
  // carry another browser's prefix for the same site.
  var web = id.match(/^(?:brave|chrome|chromium|msedge|vivaldi|opera)-([^_\/]+\.[^_\/]+)(__?.*)$/i)
  var wanted = [id.toLowerCase()]
  if (web) wanted.push(("chrome-" + web[1] + web[2]).toLowerCase())
  // Omarchy's own terminal windows are shared by several launchers.
  var shared = id.indexOf("org.omarchy.") === 0
  var name = ""
  var ambiguous = false
  for (var i = 0; entries && i < entries.length; i++) {
    var entry = entries[i]
    if (!entry || !entry.name) continue
    if (String(entry.id || "").toLowerCase() === wanted[0]) return String(entry.name)
    if (shared || wanted.indexOf(String(entry.startupClass || "").toLowerCase()) < 0) continue
    if (name !== "" && name !== String(entry.name)) ambiguous = true
    name = String(entry.name)
  }
  if (name !== "" && !ambiguous) return name
  if (web) return web[1].replace(/^(www|web|app)\./i, "")
  var base = /^(org|com|net|io|dev|app|me|de|xyz|be|tv|page)\.[^.]+\../i.test(id) ? id.split(".").pop() : id
  var label = base.replace(/[-_]+/g, " ").trim() || id
  return label.charAt(0).toUpperCase() + label.slice(1)
}
