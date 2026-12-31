import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons as Commons
import "Shared.js" as Shared

// Always-loaded FocusGuard service: manages the event-driven Python daemon,
// tells it when keyboard and mouse input stops, watches user config edits, and
// exposes IPC commands for hotkeys and CLI queries.
Item {
  id: root

  property var shell: null
  property var manifest: null

  readonly property string pluginFolder: decodeURIComponent(
    String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/$/, ""))
  readonly property string daemonBin: pluginFolder + "/bin/focusguard-daemon.py"
  readonly property string cliBin: pluginFolder + "/bin/focusguard"

  property string configPath: Quickshell.env("HOME") + "/.config/focusguard/config.json"
  property int afkTimeoutSeconds: 180

  property bool daemonReady: false
  property bool shuttingDown: false
  property int restartAttempts: 0
  readonly property int maxRestartAttempts: 5

  property var active: ({
    app: "",
    title: "",
    category: "Uncategorized",
    group: "neutral",
    override: "auto",
    appOverride: null
  })
  property var today: ({
    workSec: 0,
    playSec: 0,
    neutralSec: 0,
    afkSec: 0,
    playBankRemainingSec: 0,
    playBankEarnedSec: 0,
    playBankEnabled: true
  })
  // The labels to choose from: { id, group, label }, label null for a built-in name.
  property var activities: Shared.builtinActivities()
  property string enforcementMode: "enforce"
  // Which drawing the bar and the popup show: "peak" or "badge".
  property string barIcon: Shared.BAR_ICONS[0]
  // The main switch. Off: nothing is tracked, limited, or reminded.
  property bool switchedOn: true
  property var coach: ({ phase: "idle", leftSec: 0, totalSec: 0, paused: "", focusMinutes: 50, breakMinutes: 10 })
  // Who the daemon says is there: "active", "watching", or "away" (afk), and why.
  property bool afk: false
  property string presence: "active"
  property string presenceReason: "input"
  // When input was last seen, in seconds; set when it stops.
  property real lastInput: 0
  property var alert: ({
    level: "none",
    ruleId: "",
    ruleName: "",
    remainingSec: 0
  })
  property var snapshot: ({
    range: "today",
    summary: ({ workSec: 0, playSec: 0, neutralSec: 0, afkSec: 0 }),
    categories: [],
    topApps: [],
    topTitles: [],
    hourly: [],
    limits: [],
    configPath: ""
  })
  property string lastExportPath: ""
  property string lastError: ""

  function sendCommand(obj) {
    if (!daemonProc.running) return false
    try {
      daemonProc.write(JSON.stringify(obj) + "\n")
      return true
    } catch (e) {
      console.warn("focusguard: failed writing to daemon: " + e)
      return false
    }
  }

  // The daemon decides what no input means: watching something, or away.
  function sendInputState() {
    var msg = { cmd: "input", idle: idleMonitor.isIdle }
    if (idleMonitor.isIdle && root.lastInput > 0) msg.lastInput = root.lastInput
    sendCommand(msg)
  }

  // A retimed IdleMonitor may keep reporting the old state unless it is pulsed
  // off (Omarchy's own idle service does the same). While idle that pulse would
  // read as the user coming back, so it waits until they have.
  function retimeIdleMonitor() {
    if (idleMonitor.isIdle || idleMonitor.timeout === root.afkTimeoutSeconds) return
    idleMonitor.timeout = root.afkTimeoutSeconds
    idleRearmTimer.restart()
  }

  onAfkTimeoutSecondsChanged: retimeIdleMonitor()

  // Asks for the current totals without building a full snapshot.
  function refresh() {
    sendCommand({ cmd: "ping" })
  }

  function requestSnapshot(range) {
    var r = String(range || "today")
    if (r === "7d") r = "week"
    sendCommand({ cmd: "snapshot", range: r })
  }

  function setEnforcement(mode) {
    var normalized = String(mode) === "remind" ? "remind" : "enforce"
    root.enforcementMode = normalized
    sendCommand({ cmd: "set_enforcement", mode: normalized })
  }

  function setPower(on) {
    return sendCommand({ cmd: "power", on: on === true })
  }

  // action: start, stop (a break too), skip (a break only), extend, dismiss, or
  // seen; "stop:12" acts only on session 12.
  function session(action, focusMinutes, breakMinutes) {
    var msg = { cmd: "session", action: String(action || "") }
    if (focusMinutes > 0) msg.focus = Math.round(focusMinutes)
    if (breakMinutes > 0) msg["break"] = Math.round(breakMinutes)
    return sendCommand(msg)
  }

  // A group or activity name the daemon knows, or "auto". A label can be given
  // by the name the user sees. The daemon also knows the user's own ids ("my-...") after they are removed, so those go through.
  function overrideName(name) {
    var known = ["focus", "chill", "neutral", "gaming", "chilling", "work", "play", "productivity", "leisure"]
    known = known.concat(Shared.builtinActivities().concat(root.activities).map(function(a) { return a.id }))
    var wanted = String(name || "").trim().toLowerCase()
    var named = root.activities.filter(function(a) { return String(a.label || "").toLowerCase() === wanted })
    if (wanted && named.length) return named[0].id
    return known.indexOf(wanted) < 0 && wanted.indexOf("my-") !== 0 ? "auto" : wanted
  }

  function setOverride(group) {
    var g = overrideName(group)
    sendCommand({ cmd: "override", group: g })
  }

  function setAppOverride(app, group, minutes) {
    var cleanApp = String(app || "").trim()
    if (!cleanApp) return
    sendCommand({
      cmd: "app_override",
      app: cleanApp,
      group: String(group || "auto"),
      minutes: Number(minutes || 0)
    })
  }

  function snoozeRule(ruleId, minutes) {
    sendCommand({
      cmd: "snooze",
      ruleId: String(ruleId || ""),
      minutes: Math.max(1, Number(minutes || 5))
    })
  }

  function toggleRule(ruleId) {
    if (!ruleId) return
    sendCommand({ cmd: "toggle_rule", ruleId: String(ruleId) })
  }

  function setRuleMode(ruleId, mode) {
    if (!ruleId) return
    var m = String(mode || "remind")
    if (m !== "remind" && m !== "timer" && m !== "block") m = "remind"
    sendCommand({ cmd: "set_rule_mode", ruleId: String(ruleId), mode: m })
  }

  function addRuleForApp(app, mode, dailyMinutes) {
    var cleanApp = String(app || "").trim()
    if (!cleanApp) return
    var m = String(mode || "timer")
    if (m !== "remind" && m !== "timer" && m !== "block") m = "timer"
    var escaped = cleanApp.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    var suffix = m === "block" ? " Block" : (m === "timer" ? " Timer" : " Reminder")
    sendCommand({
      cmd: "add_rule",
      rule: {
        name: cleanApp + suffix,
        enabled: true,
        matchType: "app",
        pattern: "^" + escaped + "$",
        mode: m,
        dailyMinutes: Math.max(0, Number(dailyMinutes === undefined ? 30 : dailyMinutes)),
        usePlayBank: false,
        schedule: null,
        action: "close"
      }
    })
  }

  function exportData(format, range) {
    var fmt = String(format || "aw-json")
    if (fmt === "aw") fmt = "aw-json"
    if (fmt !== "aw-json" && fmt !== "csv") fmt = "aw-json"
    var r = String(range || "today")
    if (r === "7d") r = "week"
    sendCommand({
      cmd: "export",
      format: fmt,
      range: r
    })
  }

  function openConfig() {
    var target = (root.snapshot && root.snapshot.configPath) ? String(root.snapshot.configPath) : root.configPath
    if (target) Quickshell.execDetached(["xdg-open", target])
  }

  function openDashboard() {
    Quickshell.execDetached([root.cliBin, "dashboard"])
  }

  function applyStatePayload(msg) {
    // Set only when it differs: the popup rebuilds its buttons from it.
    if (msg.activities !== undefined) {
      var activities = Shared.cleanActivities(msg.activities)
      if (JSON.stringify(activities) !== JSON.stringify(root.activities)) root.activities = activities
    }
    if (msg.active && typeof msg.active === "object") {
      var appOv = null
      if (msg.active.appOverride && typeof msg.active.appOverride === "object") {
        appOv = {
          group: String(msg.active.appOverride.group || ""),
          remainingSec: Number(msg.active.appOverride.remainingSec || 0)
        }
      }
      root.active = {
        app: String(msg.active.app || ""),
        title: String(msg.active.title || ""),
        category: String(msg.active.category || "Uncategorized"),
        group: String(msg.active.group || "neutral"),
        override: String(msg.active.override || "auto"),
        appOverride: appOv,
        source: String(msg.active.source || "default"),
        confidence: Number(msg.active.confidence || 0),
        guess: String(msg.active.guess || ""),
        because: Array.isArray(msg.active.because) ? msg.active.because.slice(0, 3).map(String) : [],
        unsure: msg.active.unsure === true,
        activity: String(msg.active.activity || ""),
        activityUnsure: msg.active.activityUnsure === true,
        chosen: msg.active.chosen === true
      }
    }
    if (msg.today && typeof msg.today === "object") {
      root.today = {
        workSec: Number(msg.today.workSec || 0),
        playSec: Number(msg.today.playSec || 0),
        neutralSec: Number(msg.today.neutralSec || 0),
        afkSec: Number(msg.today.afkSec || 0),
        playBankRemainingSec: Number(msg.today.playBankRemainingSec || 0),
        playBankEarnedSec: Number(msg.today.playBankEarnedSec || 0),
        playBankEnabled: msg.today.playBankEnabled !== false
      }
    }
    if (typeof msg.enforcementMode === "string") {
      root.enforcementMode = msg.enforcementMode === "remind" ? "remind" : "enforce"
    }
    if (typeof msg.afk === "boolean") {
      root.afk = msg.afk
    }
    if (typeof msg.presenceReason === "string") root.presenceReason = msg.presenceReason
    if (typeof msg.presence === "string") root.presence = msg.presence
    if (msg.barIcon !== undefined) root.barIcon = Shared.barIcon(msg.barIcon)
    if (typeof msg.enabled === "boolean") root.switchedOn = msg.enabled
    if (msg.coach && typeof msg.coach === "object") {
      root.coach = {
        phase: String(msg.coach.phase || "idle"),
        leftSec: Number(msg.coach.leftSec || 0),
        totalSec: Number(msg.coach.totalSec || 0),
        paused: String(msg.coach.paused || ""),
        focusMinutes: Number(msg.coach.focusMinutes || 50),
        breakMinutes: Number(msg.coach.breakMinutes || 10)
      }
    }
    if (msg.alert && typeof msg.alert === "object") {
      root.alert = {
        level: String(msg.alert.level || "none"),
        ruleId: String(msg.alert.ruleId || ""),
        ruleName: String(msg.alert.ruleName || ""),
        remainingSec: Number(msg.alert.remainingSec || 0)
      }
    }
    if (typeof msg.afkTimeoutSeconds === "number" && msg.afkTimeoutSeconds >= 10) {
      root.afkTimeoutSeconds = Math.round(msg.afkTimeoutSeconds)
    }
    if (typeof msg.configPath === "string" && msg.configPath !== "") {
      root.configPath = msg.configPath
    }
  }

  function handleDaemonLine(rawLine) {
    var line = String(rawLine || "").trim()
    if (!line) return
    var msg
    try {
      msg = JSON.parse(line)
    } catch (e) {
      console.warn("focusguard: invalid JSON from daemon: " + e)
      return
    }
    if (!msg || typeof msg !== "object") return

    if (!root.daemonReady) {
      root.daemonReady = true
      // A daemon that restarted while nobody was there has to be told.
      if (idleMonitor.isIdle) root.sendInputState()
    }
    root.restartAttempts = 0

    var kind = String(msg.type || msg.event || "")
    if (kind === "snapshot") {
      var snap = (msg.snapshot && typeof msg.snapshot === "object") ? msg.snapshot : msg
      root.snapshot = {
        range: String(snap.range || "today"),
        summary: snap.summary && typeof snap.summary === "object"
          ? snap.summary
          : ({ workSec: 0, playSec: 0, neutralSec: 0, afkSec: 0 }),
        categories: Array.isArray(snap.categories) ? snap.categories : [],
        topApps: Array.isArray(snap.topApps) ? snap.topApps : [],
        topTitles: Array.isArray(snap.topTitles) ? snap.topTitles : [],
        hourly: Array.isArray(snap.hourly) ? snap.hourly : [],
        limits: Array.isArray(snap.limits) ? snap.limits : [],
        configPath: String(snap.configPath || root.configPath)
      }
      if (root.snapshot.configPath !== "") root.configPath = root.snapshot.configPath
      applyStatePayload(msg)
    } else if (kind === "export" || kind === "exported") {
      root.lastExportPath = String(msg.path || "")
    } else if (kind === "error") {
      root.lastError = String(msg.message || msg.error || "")
    } else {
      root.lastError = ""
      applyStatePayload(msg)
    }
  }

  IdleMonitor {
    id: idleMonitor
    enabled: !idleRearmTimer.running
    timeout: 180
    // Real input only. Whether something that keeps the screen awake means
    // somebody is watching is for the daemon to find out.
    respectInhibitors: false
    onIsIdleChanged: {
      if (isIdle) root.lastInput = Date.now() / 1000 - timeout
      root.sendInputState()
      if (!isIdle) root.retimeIdleMonitor()
    }
  }

  Timer {
    id: idleRearmTimer
    interval: 150
    repeat: false
  }

  Process {
    id: daemonProc
    command: ["python3", root.daemonBin]
    stdinEnabled: true
    stdout: SplitParser {
      onRead: function(line) { root.handleDaemonLine(line) }
    }
    stderr: SplitParser {
      onRead: function(line) {
        var text = String(line || "").trim()
        if (text) console.warn("focusguard-daemon: " + text)
      }
    }
    onExited: function(code, status) {
      root.daemonReady = false
      if (!root.shuttingDown && root.restartAttempts < root.maxRestartAttempts) {
        root.restartAttempts++
        restartTimer.restart()
      }
    }
  }

  Timer {
    id: restartTimer
    interval: 3000
    repeat: false
    onTriggered: {
      if (!root.shuttingDown && !daemonProc.running) daemonProc.running = true
    }
  }

  FileView {
    id: configFile
    path: root.configPath
    blockLoading: true
    watchChanges: root.configPath !== ""
    printErrors: false
    onFileChanged: root.sendCommand({ cmd: "reload" })
  }

  Commons.ShellIpc {
    target: "focusguard"

    function status(): string {
      return JSON.stringify({
        daemonReady: root.daemonReady,
        enforcementMode: root.enforcementMode,
        afk: root.afk,
        presence: root.presence,
        presenceReason: root.presenceReason,
        active: root.active,
        today: root.today,
        coach: root.coach,
        switchedOn: root.switchedOn,
        alert: root.alert
      })
    }

    function mode(m: string): string {
      // Anything else must not turn closing on.
      if (["enforce", "remind"].indexOf(m) < 0) return "use: enforce, remind"
      root.setEnforcement(m)
      return m
    }

    function override(g: string): string {
      var name = root.overrideName(g)
      root.setOverride(name)
      return name
    }

    function power(state: string): string {
      if (["on", "off", "toggle"].indexOf(state) < 0) return "use: on, off, toggle"
      var on = state === "toggle" ? !root.switchedOn : state === "on"
      return root.setPower(on) ? (on ? "on" : "off") : "not-running"
    }

    function session(action: string): string {
      var known = ["start", "stop", "skip", "extend", "dismiss", "seen"]
      if (!/^[a-z]+(:[0-9]+)?$/.test(action) || known.indexOf(action.split(":")[0]) < 0) return "use: " + known.join(", ")
      return root.session(action, 0, 0) ? action : "not-running"
    }

    function study(app: string, minutes: int): string {
      var targetApp = String(app || "").trim() || String(root.active.app || "").trim()
      var mins = minutes > 0 ? minutes : 60
      if (!targetApp) return "no-active-app"
      root.setAppOverride(targetApp, "studying", mins)
      return targetApp + ":" + mins + "m"
    }

    function dashboard(): string {
      root.openDashboard()
      return "ok"
    }
  }

  Component.onCompleted: {
    // Read here once, so the bar does not start with the other icon until the daemon answers.
    root.barIcon = Shared.barIconIn(configFile.text())
    Shared.setService(root)
    daemonProc.running = true
  }

  Component.onDestruction: {
    root.shuttingDown = true
    restartTimer.stop()
    if (Shared.service === root) Shared.setService(null)
    if (daemonProc.running) daemonProc.running = false
  }
}
