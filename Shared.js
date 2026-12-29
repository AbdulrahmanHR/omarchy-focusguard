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
