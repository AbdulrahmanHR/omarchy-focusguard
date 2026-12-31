import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Shared.js" as Shared

// FocusGuard compact bar widget & zero-scroll quick-control popup.
// Zero background timers: live state is pushed by Service.qml over Hyprland IPC.
// Charts, full history, rules, categories, and settings live in the Dashboard web app.
Panel {
  id: root

  moduleName: "io.github.abdulrahmanhr.focusguard"
  ipcTarget: "io.github.abdulrahmanhr.focusguard"
  readonly property string pluginId: "io.github.abdulrahmanhr.focusguard"

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  property var shell: null
  property var sharedService: Shared.service
  readonly property var _sharedListener: function(inst) { root.sharedService = inst }
  Component.onCompleted: sharedService = Shared.subscribe(_sharedListener)
  Component.onDestruction: Shared.unsubscribe(_sharedListener)

  readonly property var shellApi: root.shell ? root.shell : (root.bar ? root.bar.shell : null)
  readonly property var fg: (shellApi && typeof shellApi.serviceFor === "function"
    ? shellApi.serviceFor(pluginId) : null) || sharedService

  // Theme colors only, so the popup follows every Omarchy theme. Red stays
  // reserved for "blocked" and "nothing left".
  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color workTint: Commons.Color.accent
  readonly property color playTint: Commons.Color.warning
  readonly property color dim: Qt.darker(foreground, 1.4)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  // Material Design Nerd Font glyphs
  readonly property string breakGlyph: "󰅶"
  readonly property string dashboardGlyph: "󰄨"

  readonly property string barIcon: Shared.barIcon(fg ? fg.barIcon : "")

  // Right-click on the bar icon flips this and saves it with the widget.
  readonly property bool minutesVisible: Boolean(setting("showMinutes", true))

  // Live service bindings
  readonly property bool daemonReady: fg ? Boolean(fg.daemonReady) : false
  readonly property bool switchedOn: !fg || fg.switchedOn !== false
  readonly property bool live: daemonReady && switchedOn
  readonly property bool isAfk: fg ? Boolean(fg.afk) : false
  // Nothing typed for a while, but a video is playing.
  readonly property bool isWatching: !isAfk && Boolean(fg) && String(fg.presence || "") === "watching"
  readonly property string enforcementMode: fg && fg.enforcementMode ? String(fg.enforcementMode) : "enforce"
  readonly property var activeInfo: fg && fg.active
    ? fg.active
    : ({ app: "", title: "", category: "", group: "neutral", override: "auto", appOverride: null })
  readonly property var todayInfo: fg && fg.today
    ? fg.today
    : ({ workSec: 0, playSec: 0, neutralSec: 0, afkSec: 0, playBankRemainingSec: 0, playBankEarnedSec: 0, playBankEnabled: true })
  readonly property var alertInfo: fg && fg.alert
    ? fg.alert
    : ({ level: "none", ruleId: "", ruleName: "", remainingSec: 0 })

  readonly property var coachInfo: fg && fg.coach
    ? fg.coach
    : ({ phase: "idle", leftSec: 0, totalSec: 0, paused: "", focusMinutes: 50, breakMinutes: 10 })
  readonly property string phase: live ? String(coachInfo.phase || "idle") : "idle"
  readonly property int phaseLeftSec: Math.max(0, Number(coachInfo.leftSec || 0))
  // Lengths being picked; saved when the session starts.
  property int focusMinutes: 50
  property int breakMinutes: 10
  property bool lengthsPicked: false
  onCoachInfoChanged: readLengths()
  function readLengths() {
    if (lengthsPicked) return
    focusMinutes = Number(coachInfo.focusMinutes || 50)
    breakMinutes = Number(coachInfo.breakMinutes || 10)
  }

  readonly property string alertLevel: String(alertInfo.level || "none")
  readonly property bool isAlerting: live && (alertLevel === "warn" || alertLevel === "blocked")
  readonly property color alertTint: alertLevel === "blocked" ? root.urgent : root.playTint

  readonly property int workSec: Math.max(0, Number(todayInfo.workSec || 0))
  readonly property int playSec: Math.max(0, Number(todayInfo.playSec || 0))
  readonly property int trackedFocusSec: workSec + playSec
  readonly property int workSharePct: Shared.safePercent(workSec, trackedFocusSec)
  readonly property real workRatio: trackedFocusSec > 0 ? Math.max(0, Math.min(1, workSec / trackedFocusSec)) : 0

  readonly property bool playBankEnabled: todayInfo.playBankEnabled !== false
  readonly property int playBankRemSec: Math.max(0, Number(todayInfo.playBankRemainingSec || 0))
  readonly property bool playBankEmpty: live && playBankEnabled && playBankRemSec <= 0

  readonly property string activeAppName: String(activeInfo.app || "").trim()
  readonly property string activeWindowTitle: String(activeInfo.title || "").trim()
  readonly property string activeGroup: String(activeInfo.group || "neutral").toLowerCase()
  readonly property string activeOverride: String(activeInfo.override || "auto").toLowerCase()
  // Said only when there is something to say: a clear guess just lights its button.
  readonly property string activity: String(activeInfo.activity || "")
  readonly property bool unsure: activeInfo.unsure === true || activeInfo.activityUnsure === true
  readonly property string statusNote: {
    if (activeInfo.source === "privacy") return strings.t("note.private")
    if (unsure) return strings.t("note.unsure")
    return activity === "" ? strings.t("note.neutral") : ""
  }

  // The user's labels, laid out as on screen: groups, their lines, and buttons.
  readonly property var activities: fg && fg.activities ? fg.activities : Shared.builtinActivities()
  readonly property var activityRows: nameMetrics.font
    ? Shared.activityLines(activities, activityGrid.cells, cellsFor) : []

  // Bold, as a lit button is, so lighting one never moves the others.
  FontMetrics {
    id: nameMetrics
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
    font.bold: true
  }

  // Cells of the grid a button needs to show its name in full. The popup's own
  // words fit in one.
  function cellsFor(activity) {
    if (!activity.label) return 1
    var needed = nameMetrics.advanceWidth(activity.label) + Style.space(8)
    return Math.ceil((needed + activityGrid.gap) / (activityGrid.cellWidth + activityGrid.gap))
  }

  function activityName(id) {
    for (var i = 0; i < activities.length; i++)
      if (activities[i].id === id && activities[i].label) return activities[i].label
    return strings.t("activity." + id, id)
  }

  readonly property bool hasActiveApp: live && !isAfk && activeAppName !== ""

  readonly property string modeBadgeText: enforcementMode === "remind"
    ? strings.t("panel.mode.remind")
    : strings.t("panel.mode.enforce")

  readonly property string activeAppLabel: friendlyAppName(activeAppName)

  readonly property string heroTitle: {
    if (!daemonReady) return strings.t("panel.title")
    if (!switchedOn) return strings.t("hero.off")
    if (phase === "focus") return strings.t("hero.focusLeft").arg(countdown(phaseLeftSec))
    if (phase === "break") return strings.t("hero.breakLeft").arg(countdown(phaseLeftSec))
    if (playBankEmpty) return strings.t("hero.playEmpty")
    if (playBankEnabled) return strings.t("hero.playLeft").arg(Shared.formatDuration(playBankRemSec))
    if (trackedFocusSec > 0) return strings.t("hero.productive").arg(Commons.I18n.formatNumber(workSharePct))
    return strings.t("panel.title")
  }
  readonly property string heroMeta: {
    if (!daemonReady) return strings.t("panel.offline")
    if (!switchedOn) return strings.t("hero.offMeta")
    if (phase === "break") return strings.t("hero.breakMeta")
    if (phase === "focus") {
      if (coachInfo.paused === "leisure") return strings.t("hero.pausedLeisure")
      if (coachInfo.paused === "away") return strings.t("hero.pausedAway")
      return strings.t("hero.focusMeta")
    }
    if (trackedFocusSec <= 0) return strings.t("summary.empty")
    return playBankEnabled
      ? strings.t("hero.productive").arg(Commons.I18n.formatNumber(workSharePct))
      : ""
  }

  readonly property string barLabel: {
    if (!live) return ""
    if (alertLevel === "blocked") return strings.t("bar.blocked")
    if (alertLevel === "warn") return Shared.formatDuration(alertInfo.remainingSec)
    if (phase !== "idle") return countdown(phaseLeftSec)
    if (playBankEnabled) return Shared.formatDuration(playBankRemSec)
    if (trackedFocusSec > 0) return Commons.I18n.formatNumber(workSharePct) + "%"
    return ""
  }

  readonly property string barTooltip: {
    if (!daemonReady) return strings.t("bar.tooltip.offline")
    if (!switchedOn) return strings.t("bar.tooltip.off")
    var workStr = Shared.formatDuration(workSec)
    var playStr = Shared.formatDuration(playSec)
    if (isAfk) {
      return strings.t("bar.tooltip.afk")
        .arg(modeBadgeText)
        .arg(workStr)
        .arg(playStr)
    }
    var app = Shared.neutralizeMarkup(activeAppLabel || strings.t("panel.noActiveWindow"))
    var cat = activity !== "" ? activityName(activity) : strings.t("note.neutral")
    // The label last: arg() would fill in a "%1" that is part of it.
    return strings.t("bar.tooltip.active")
      .arg(modeBadgeText)
      .arg(workStr)
      .arg(playStr)
      .arg(app)
      .arg(cat)
  }

  // Rounded up, so a 50 minute session opens on 50m and never shows 0m early.
  function countdown(seconds) {
    return Shared.formatDuration(Math.ceil(Math.max(0, seconds) / 60) * 60)
  }

  function friendlyAppName(appId) {
    return Shared.appLabel(appId, DesktopEntries.applications.values)
  }

  function toggleMinutes() {
    var shellRef = root.shellApi
    if (!shellRef || typeof shellRef.updateEntryInline !== "function") return
    var next = {}
    for (var key in root.settings) if (key !== "id") next[key] = root.settings[key]
    next.showMinutes = !root.minutesVisible
    shellRef.updateEntryInline(root.moduleName, next)
  }

  function launchDashboard() {
    if (root.fg) root.fg.openDashboard()
    root.close()
  }

  function snooze() {
    if (root.fg) root.fg.snoozeRule(root.alertInfo.ruleId, 5)
  }

  // Pressing your own choice again takes it back.
  function chooseActivity(name) {
    if (!root.fg || !root.hasActiveApp) return
    root.fg.setOverride(root.activeInfo.chosen === true && !root.unsure && root.activity === name ? "auto" : name)
  }

  function toggleSession() {
    if (!root.fg) return
    if (root.phase === "idle") root.fg.session("start", root.focusMinutes, root.breakMinutes)
    else root.fg.session("stop", 0, 0)
  }

  function extendSession() {
    if (root.fg) root.fg.session("extend", 0, 0)
  }

  // Steps of 5, except for breaks shorter than that.
  function stepLength(which, direction) {
    lengthsPicked = true
    if (which === "focusLength") focusMinutes = Math.max(5, Math.min(240, nextFive(focusMinutes, direction)))
    else if (direction < 0 ? breakMinutes <= 5 : breakMinutes < 5) breakMinutes = Math.max(1, breakMinutes + direction)
    else breakMinutes = Math.min(60, nextFive(breakMinutes, direction))
  }

  function nextFive(minutes, direction) {
    return direction > 0 ? (Math.floor(minutes / 5) + 1) * 5 : (Math.ceil(minutes / 5) - 1) * 5
  }

  function togglePower() {
    if (root.fg) root.fg.setPower(!root.switchedOn)
  }

  function toggleEnforcement() {
    if (root.fg) root.fg.setEnforcement(root.enforcementMode === "remind" ? "enforce" : "remind")
  }

  // One cursor shared by keyboard and mouse. Its targets lie in rows, as they
  // do on screen. Left and right change a length instead of moving off it.
  property bool cursorActive: false
  property string cursorTarget: "dashboard"
  readonly property var cursorRows: {
    var rows = [daemonReady ? ["dashboard", "power"] : ["dashboard"]]
    if (isAlerting) rows.push(["snooze"])
    if (hasActiveApp) {
      activityRows.forEach(function(row) {
        row.lines.forEach(function(line) {
          rows.push(line.map(function(button) { return "activity:" + button.id }))
        })
      })
    }
    if (live) {
      rows.push(phase === "break" ? ["session", "extend"] : ["session"])
      if (phase === "idle") rows.push(["focusLength"], ["breakLength"])
      rows.push(["enforce"])
    }
    return rows
  }
  onCursorRowsChanged: if (rowOf(cursorTarget) < 0) cursorTarget = "dashboard"

  function rowOf(target) {
    for (var i = 0; i < cursorRows.length; i++) if (cursorRows[i].indexOf(target) >= 0) return i
    return -1
  }

  function cursorOn(target) { return cursorActive && cursorTarget === target }

  function pointAt(target) {
    cursorTarget = target
    cursorActive = true
  }

  function moveCursor(dx, dy) {
    if (!cursorActive) { cursorActive = true; return }
    if (dx !== 0 && (cursorTarget === "focusLength" || cursorTarget === "breakLength")) {
      stepLength(cursorTarget, dx)
      return
    }
    var at = rowOf(cursorTarget)
    var row = cursorRows[at]
    var column = row.indexOf(cursorTarget)
    if (dy === 0) {
      cursorTarget = row[Math.max(0, Math.min(row.length - 1, column + dx))]
      return
    }
    var next = cursorRows[Math.max(0, Math.min(cursorRows.length - 1, at + dy))]
    if (next === row) return
    // Straight up or down between activities; from elsewhere, to the lit one.
    var beside = cursorTarget.indexOf("activity:") === 0
      ? Shared.activityBeside(activityRows, cursorTarget.slice(9), dy) : ""
    cursorTarget = beside !== "" ? "activity:" + beside
      : next[Math.max(0, next.indexOf("activity:" + activity))]
  }

  function activateCursor() {
    if (!cursorActive) return
    if (cursorTarget === "dashboard") launchDashboard()
    else if (cursorTarget === "power") togglePower()
    else if (cursorTarget === "snooze") snooze()
    else if (cursorTarget.indexOf("activity:") === 0) chooseActivity(cursorTarget.slice(9))
    else if (cursorTarget === "session") toggleSession()
    else if (cursorTarget === "extend") extendSession()
    else if (cursorTarget === "enforce") toggleEnforcement()
  }

  component Label: Text {
    textFormat: Text.PlainText
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.body
    elide: Text.ElideRight
  }

  // Every text button in the popup.
  component TextButton: Button {
    property string target: ""
    fontFamily: root.fontFamily
    fontSize: Style.font.bodySmall
    foreground: root.foreground
    bordered: true
    hasCursor: root.cursorOn(target)
    onHovered: function(on) { if (on) root.pointAt(target) }
  }

  // The bold line that opens a section, with a quiet one under it.
  component SectionLabels: Column {
    property alias title: titleLabel.text
    property alias hint: hintLabel.text
    property alias titleColor: titleLabel.color
    property real titleInset: 0  // room for a note beside the title
    spacing: Style.space(2)

    Label { id: titleLabel; width: parent.width - parent.titleInset; font.bold: true }
    Label {
      id: hintLabel
      visible: text !== ""
      width: parent.width
      maximumLineCount: 1
      color: root.dim
      font.pixelSize: Style.font.bodySmall
    }
  }

  // "-  Focus 50m  +"
  component LengthPicker: CursorSurface {
    id: picker
    property string target: ""
    property string label: ""
    implicitHeight: startButton.implicitHeight
    foreground: root.foreground
    bordered: true
    hasCursor: root.cursorOn(target)

    HoverHandler { onHoveredChanged: if (hovered) root.pointAt(picker.target) }

    PanelActionButton {
      id: lessButton
      anchors.left: parent.left
      anchors.leftMargin: Style.space(1)
      anchors.verticalCenter: parent.verticalCenter
      size: parent.height - Style.space(2)
      iconText: "󰍴"
      foreground: root.foreground
      fontFamily: root.fontFamily
      onClicked: root.stepLength(picker.target, -1)
    }
    Label {
      anchors.left: lessButton.right
      anchors.right: moreButton.left
      anchors.verticalCenter: parent.verticalCenter
      horizontalAlignment: Text.AlignHCenter
      font.pixelSize: Style.font.bodySmall
      text: picker.label
    }
    PanelActionButton {
      id: moreButton
      anchors.right: parent.right
      anchors.rightMargin: Style.space(1)
      anchors.verticalCenter: parent.verticalCenter
      size: parent.height - Style.space(2)
      iconText: "󰐕"
      foreground: root.foreground
      fontFamily: root.fontFamily
      onClicked: root.stepLength(picker.target, 1)
    }
  }

  // A labeled on/off row; the whole row is the click target.
  component SwitchRow: CursorSurface {
    id: switchRow
    property string target: ""
    property string title: ""
    property string hint: ""
    property bool checked: false
    signal toggled()

    // The highlight reaches past the text, so the text lines up with the rest.
    x: -Style.space(8)
    width: parent ? parent.width + Style.space(8) * 2 : implicitWidth
    implicitHeight: switchLabels.implicitHeight + Style.space(6) * 2
    foreground: root.foreground
    hasCursor: root.cursorOn(target)

    SectionLabels {
      id: switchLabels
      anchors.left: parent.left
      anchors.leftMargin: Style.space(8)
      anchors.right: rowSwitch.left
      anchors.rightMargin: Style.space(12)
      anchors.verticalCenter: parent.verticalCenter
      title: switchRow.title
      hint: switchRow.hint
    }

    ToggleSwitch {
      id: rowSwitch
      anchors.right: parent.right
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      interactive: false
      checked: switchRow.checked
      foreground: root.foreground
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onContainsMouseChanged: if (containsMouse) root.pointAt(switchRow.target)
      onClicked: switchRow.toggled()
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (!opened) return
    cursorActive = false
    cursorTarget = "dashboard"
    lengthsPicked = false
    readLengths()
    if (fg) fg.refresh()
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  Component {
    id: barMark
    Mark { icon: root.barIcon; color: button.foreground }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.phase === "break" ? root.breakGlyph : ""
    iconComponent: root.phase === "break" ? null : barMark
    labelText: !vertical && (root.minutesVisible || root.alertLevel === "blocked") ? root.barLabel : ""
    active: root.isAlerting
    useActiveColor: true
    activeColor: root.urgent
    // The bar's own, which stays readable on the wallpaper. The popup has root.foreground.
    foreground: root.isAlerting ? root.urgent : (root.bar && root.bar.barForeground ? root.bar.barForeground : root.foreground)
    dimmed: !root.live
    tooltipText: root.barTooltip
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) {
        root.toggleMinutes()
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(376))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onMoveRequested: function(dx, dy) { root.moveCursor(dx, dy) }
      onActivateRequested: root.activateCursor()

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: Style.space(12)

        PanelHero {
          foreground: root.playBankEmpty && root.phase === "idle" ? root.urgent : root.foreground
          fontFamily: root.fontFamily
          title: root.heroTitle
          meta: root.heroMeta
          iconOpacity: root.live ? 1.0 : 0.5
          iconComponent: Component {
            Item {
              readonly property color tint: root.isAlerting ? root.alertTint : root.foreground
              implicitWidth: Style.font.display * 1.15
              implicitHeight: implicitWidth
              Mark {
                anchors.centerIn: parent
                visible: root.phase !== "break"
                icon: root.barIcon
                size: parent.implicitWidth
                color: parent.tint
              }
              Label {
                anchors.centerIn: parent
                visible: root.phase === "break"
                text: root.breakGlyph
                color: parent.tint
                font.pixelSize: Style.font.display
              }
            }
          }
          trailingControl: Component {
            Row {
              spacing: Style.space(4)
              // The switch keeps room for its cursor ring; without this it would
              // sit left of everything else on the right edge.
              rightPadding: powerSwitch.visible ? -powerSwitch.cursorPad : 0

              PanelActionButton {
                anchors.verticalCenter: parent.verticalCenter
                iconText: root.dashboardGlyph
                tooltipText: strings.t("panel.dashboard")
                size: Style.space(28)
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                hasCursor: root.cursorOn("dashboard")
                onHovered: function(on) { if (on) root.pointAt("dashboard") }
                onClicked: root.launchDashboard()
              }

              // Everything on or off
              ToggleSwitch {
                id: powerSwitch
                visible: root.daemonReady
                anchors.verticalCenter: parent.verticalCenter
                checked: root.switchedOn
                foreground: root.foreground
                hasCursor: root.cursorOn("power")
                onHovered: function(on) { if (on) root.pointAt("power") }
                onToggled: root.togglePower()

                PanelToolTip {
                  visible: powerSwitch.containsMouse
                  text: root.switchedOn ? strings.t("power.turnOff") : strings.t("power.turnOn")
                  fontFamily: root.fontFamily
                }
              }
            }
          }
        }

        // Limit running out, or already reached
        Rectangle {
          visible: root.isAlerting
          width: parent.width
          implicitHeight: snoozeButton.implicitHeight + Style.space(12)
          radius: Style.cornerRadius
          color: Util.alpha(root.alertTint, 0.14)
          border.width: 1
          border.color: Util.alpha(root.alertTint, 0.45)

          Label {
            anchors.left: parent.left
            anchors.leftMargin: Style.space(8)
            anchors.right: snoozeButton.left
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            font.bold: true
            text: root.alertLevel === "blocked"
              ? strings.t("alert.blocked").arg(root.alertInfo.ruleName || strings.t("alert.limit"))
              : strings.t("alert.warn")
                  .arg(root.alertInfo.ruleName || strings.t("alert.limit"))
                  .arg(Shared.formatDuration(root.alertInfo.remainingSec))
          }

          TextButton {
            id: snoozeButton
            target: "snooze"
            anchors.right: parent.right
            anchors.rightMargin: Style.space(6)
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("alert.snooze5")
            onClicked: root.snooze()
          }
        }

        // Focus and chill time so far today
        Column {
          visible: root.switchedOn && root.trackedFocusSec > 0
          width: parent.width
          spacing: Style.space(6)

          Item {
            id: balance
            readonly property real gap: root.workSec > 0 && root.playSec > 0 ? Style.space(2) : 0
            readonly property real barRadius: Style.cornerRadius > 0 ? height / 2 : 0
            width: parent.width
            height: Style.space(6)

            Rectangle {
              id: workBar
              anchors.left: parent.left
              height: parent.height
              width: Math.round((balance.width - balance.gap) * root.workRatio)
              radius: balance.barRadius
              color: root.workTint
              Behavior on width { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
            }
            Rectangle {
              anchors.left: workBar.right
              anchors.leftMargin: balance.gap
              anchors.right: parent.right
              height: parent.height
              radius: balance.barRadius
              color: root.playTint
            }
          }

          Item {
            width: parent.width
            implicitHeight: workTotal.implicitHeight

            Label {
              id: workTotal
              anchors.left: parent.left
              text: strings.t("summary.workTotal").arg(Shared.formatDuration(root.workSec))
              color: root.workTint
              font.pixelSize: Style.font.bodySmall
            }
            Label {
              anchors.right: parent.right
              text: strings.t("summary.playTotal").arg(Shared.formatDuration(root.playSec))
              color: root.playTint
              font.pixelSize: Style.font.bodySmall
            }
          }
        }

        PanelSeparator { visible: root.switchedOn; width: parent.width; foreground: root.foreground }

        // The window in front, and how its time counts
        Column {
          visible: root.switchedOn
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: windowLabels.implicitHeight

            SectionLabels {
              id: windowLabels
              width: parent.width
              titleInset: notes.width > 0 ? notes.width + Style.space(8) : 0
              titleColor: root.hasActiveApp ? root.foreground : root.dim
              title: root.isAfk
                ? strings.t("panel.afk")
                : (root.activeAppLabel || strings.t("panel.noActiveWindow"))
              // Not when it only repeats the app's name.
              hint: root.hasActiveApp && root.activeWindowTitle.toLowerCase() !== root.activeAppLabel.toLowerCase()
                ? root.activeWindowTitle : ""
            }
            Row {
              id: notes
              visible: root.hasActiveApp
              anchors.right: parent.right
              spacing: Style.space(8)

              Label {
                // The Watching button already says it when it is lit.
                visible: root.isWatching && (root.unsure || root.activityName(root.activity) !== text)
                elide: Text.ElideNone
                text: strings.t("note.watching")
                color: root.dim
                font.pixelSize: Style.font.bodySmall
              }
              Label {
                visible: text !== ""
                elide: Text.ElideNone
                text: root.statusNote
                color: root.unsure ? root.playTint : root.dim
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          Column {
            id: activityGrid
            readonly property real gap: Style.space(6)
            readonly property int cells: 4
            readonly property real cellWidth: Math.floor((width - Style.space(44) - gap * cells) / cells)
            // The names take what the buttons leave, so both edges line up.
            readonly property real nameWidth: width - (cellWidth + gap) * cells
            visible: root.hasActiveApp
            width: parent.width
            spacing: gap

            Repeater {
              model: root.activityRows

              Row {
                id: activityRow
                required property var modelData
                spacing: activityGrid.gap

                Label {
                  width: activityGrid.nameWidth
                  anchors.verticalCenter: parent.verticalCenter
                  text: strings.t("group." + activityRow.modelData.group)
                  wrapMode: Text.WordWrap
                  maximumLineCount: 2
                  lineHeight: 0.9
                  color: activityRow.modelData.group === "work" ? root.workTint
                    : (activityRow.modelData.group === "play" ? root.playTint : root.dim)
                  font.pixelSize: Style.font.caption
                }

                // Closer than the groups, so wrapped lines read as one.
                Column {
                  spacing: Style.space(3)

                  Repeater {
                    model: activityRow.modelData.lines

                    Row {
                      id: activityLine
                      required property var modelData
                      spacing: activityGrid.gap

                      Repeater {
                        model: activityLine.modelData

                        TextButton {
                          required property var modelData
                          readonly property string activity: modelData.id
                          readonly property bool isNow: root.activity === activity && !root.unsure
                          target: "activity:" + activity
                          width: (activityGrid.cellWidth + activityGrid.gap) * modelData.span - activityGrid.gap
                          // One height for every script: Arabic and emoji stand differently.
                          height: startButton.implicitHeight
                          horizontalPadding: Style.space(2)
                          text: root.activityName(activity)
                          selected: isNow
                          // The user's own have no hint: their name, in case it is cut short.
                          tooltipText: isNow && root.activeInfo.chosen === true
                            ? strings.t("activity.undo") : strings.t("activity." + activity + ".hint", text)
                          onClicked: root.chooseActivity(activity)
                        }
                      }
                    }
                  }
                }
              }
            }
          }
        }

        PanelSeparator {
          visible: root.live
          width: parent.width
          foreground: root.foreground
        }

        // Focus session: pick the lengths, then watch it run
        Column {
          visible: root.live
          width: parent.width
          spacing: Style.space(8)

          Item {
            width: parent.width
            implicitHeight: Math.max(sessionLabels.implicitHeight, sessionButtons.implicitHeight)

            SectionLabels {
              id: sessionLabels
              anchors.left: parent.left
              anchors.right: sessionButtons.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              title: root.phase === "break" ? strings.t("session.break") : strings.t("session.title")
              hint: root.phase === "idle"
                ? strings.t("session.idle")
                : strings.t("session.of").arg(root.countdown(Number(root.coachInfo.totalSec || 0)))
            }

            Row {
              id: sessionButtons
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(6)

              TextButton {
                id: startButton
                target: "session"
                width: Math.max(implicitWidth, Style.space(64))
                text: root.phase === "idle"
                  ? strings.t("session.start")
                  : (root.phase === "break" ? strings.t("session.skip") : strings.t("session.stop"))
                onClicked: root.toggleSession()
              }
              TextButton {
                visible: root.phase === "break"
                target: "extend"
                text: strings.t("session.extend")
                onClicked: root.extendSession()
              }
            }
          }

          Row {
            id: lengthRow
            visible: root.phase === "idle"
            width: parent.width
            spacing: Style.space(6)

            LengthPicker {
              width: (lengthRow.width - lengthRow.spacing) / 2
              target: "focusLength"
              label: strings.t("session.focusLength").arg(Shared.formatDuration(root.focusMinutes * 60))
            }
            LengthPicker {
              width: (lengthRow.width - lengthRow.spacing) / 2
              target: "breakLength"
              label: strings.t("session.breakLength").arg(Shared.formatDuration(root.breakMinutes * 60))
            }
          }

          Rectangle {
            visible: root.phase !== "idle"
            width: parent.width
            height: Style.space(4)
            radius: Style.cornerRadius > 0 ? height / 2 : 0
            color: Util.alpha(root.foreground, 0.12)

            Rectangle {
              readonly property real total: Math.max(1, Number(root.coachInfo.totalSec || 0))
              width: Math.round(parent.width * Math.max(0, Math.min(1, 1 - root.phaseLeftSec / total)))
              height: parent.height
              radius: parent.radius
              color: root.phase === "break" || root.coachInfo.paused ? root.playTint : root.workTint
              Behavior on width { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
            }
          }
        }

        PanelSeparator {
          visible: root.live
          width: parent.width
          foreground: root.foreground
        }

        // As tall as its text, so its highlight adds no space of its own.
        Item {
          visible: root.live
          width: parent.width
          implicitHeight: enforceRow.implicitHeight - Style.space(6) * 2

          SwitchRow {
            id: enforceRow
            y: -Style.space(6)
            target: "enforce"
            title: strings.t("limits.title")
            hint: root.enforcementMode === "remind" ? strings.t("limits.off") : strings.t("limits.on")
            checked: root.enforcementMode !== "remind"
            onToggled: root.toggleEnforcement()
          }
        }
      }
    }
  }
}
