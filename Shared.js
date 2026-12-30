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

// What the user can say they are doing, as the popup lays it out: one row per
// group. The same ids and groups as ACTIVITIES in bin/focusguard_core.py.
var activityRows = [
  { group: "work", ids: ["coding", "writing", "studying", "working"] },
  { group: "play", ids: ["playing", "watching", "browsing"] },
  { group: "neutral", ids: ["messaging", "worship", "errands"] }
]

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
