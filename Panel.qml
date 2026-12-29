import QtQuick
import QtQuick.Layouts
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

  moduleName: "abdo.focusguard"
  ipcTarget: "abdo.focusguard"
  readonly property string pluginId: "abdo.focusguard"

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  property var shell: null
  property var sharedService: Shared.service
  readonly property var _sharedListener: function(inst) { root.sharedService = inst }
  Component.onCompleted: sharedService = Shared.subscribe(_sharedListener)
  Component.onDestruction: Shared.unsubscribe(_sharedListener)

  readonly property var shellApi: root.shell ? root.shell : (root.bar ? root.bar.shell : null)
  readonly property var fg: (shellApi && typeof shellApi.serviceFor === "function"
    ? shellApi.serviceFor(pluginId) : null) || sharedService

  // Theme & semantic colors
  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  readonly property color warningColor: Commons.Color.warning
  readonly property color workAccent: "#a6e3a1"
  readonly property color playAccent: root.urgent
  readonly property color dim: Util.alpha(foreground, 0.68)
  readonly property color mutedText: Util.alpha(foreground, 0.50)
  readonly property color cardFill: Util.alpha(foreground, 0.045)
  readonly property color cardBorder: Util.alpha(foreground, 0.09)
  readonly property color subtleFill: Util.alpha(foreground, 0.06)
  readonly property color subtleBorder: Util.alpha(foreground, 0.11)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property int cardRadius: Math.max(Style.cornerRadius, Style.space(8))
  readonly property int pillRadius: Math.max(Style.cornerRadius, Style.space(6))
  readonly property int cardPad: Style.space(11)

  // Material Design Nerd Font glyphs
  readonly property string iconGlyph: "󰓾"
  readonly property string dashboardGlyph: "󰊓"
  readonly property string alertGlyph: "󰀦"

  // Bar label visibility (initialized from widget setting; right-click toggles)
  property bool minutesVisible: Boolean(setting("showMinutes", true))
  onSettingsChanged: minutesVisible = Boolean(setting("showMinutes", true))

  // Live service bindings
  readonly property bool daemonReady: fg ? Boolean(fg.daemonReady) : false
  readonly property bool isAfk: fg ? Boolean(fg.afk) : false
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

  readonly property string alertLevel: String(alertInfo.level || "none")
  readonly property bool isAlerting: alertLevel === "warn" || alertLevel === "blocked"
  readonly property color alertTint: alertLevel === "blocked" ? root.urgent : root.warningColor

  readonly property int workSec: Math.max(0, Number(todayInfo.workSec || 0))
  readonly property int playSec: Math.max(0, Number(todayInfo.playSec || 0))
  readonly property int trackedFocusSec: workSec + playSec
  readonly property int workSharePct: Shared.safePercent(workSec, trackedFocusSec)
  readonly property real workRatio: trackedFocusSec > 0 ? Math.max(0, Math.min(1, workSec / trackedFocusSec)) : 0
  readonly property real playRatio: trackedFocusSec > 0 ? Math.max(0, Math.min(1, playSec / trackedFocusSec)) : 0

  readonly property bool playBankEnabled: todayInfo.playBankEnabled !== false
  readonly property int playBankRemSec: Math.max(0, Number(todayInfo.playBankRemainingSec || 0))
  readonly property int playBankEarnedSec: Math.max(0, Number(todayInfo.playBankEarnedSec || 0))
  readonly property real playBankRatio: playBankEarnedSec > 0
    ? Math.max(0, Math.min(1, playBankRemSec / playBankEarnedSec))
    : (playBankRemSec > 0 ? 1 : 0)
  readonly property color playBankTint: {
    if (!playBankEnabled) return root.dim
    if (playBankRemSec <= 0) return root.urgent
    if (playBankEarnedSec > 0 && playBankRatio < 0.2) return root.warningColor
    return root.foreground
  }

  readonly property string activeAppName: String(activeInfo.app || "").trim()
  readonly property string activeWindowTitle: String(activeInfo.title || "").trim()
  readonly property string activeCategory: String(activeInfo.category || "").trim()
  readonly property string activeGroup: String(activeInfo.group || "neutral").toLowerCase()
  readonly property string activeOverride: String(activeInfo.override || "auto").toLowerCase()
  readonly property bool hasActiveApp: daemonReady && !isAfk && activeAppName !== ""

  readonly property bool hasStudySession: Boolean(
    activeInfo.appOverride
    && (String(activeInfo.appOverride.group || "") === "work" || String(activeInfo.appOverride.group || "") === "productivity")
    && Number(activeInfo.appOverride.remainingSec || 0) > 0
  )
  readonly property int studyRemainingSec: hasStudySession
    ? Math.max(0, Number(activeInfo.appOverride.remainingSec || 0))
    : 0

  readonly property string modeBadgeText: enforcementMode === "remind"
    ? strings.t("panel.mode.remind")
    : strings.t("panel.mode.enforce")

  readonly property string headerSubtitle: {
    if (!daemonReady) return strings.t("panel.offline")
    if (isAfk) return strings.t("panel.afk")
    return modeBadgeText
  }

  readonly property string barLabel: {
    if (!daemonReady) return ""
    if (alertLevel === "blocked") return strings.t("bar.blocked")
    if (alertLevel === "warn") return Shared.formatDuration(alertInfo.remainingSec)
    if (playBankEnabled) return Shared.formatDuration(playBankRemSec)
    if (trackedFocusSec > 0) return Commons.I18n.formatNumber(workSharePct) + "%"
    return ""
  }

  readonly property string barTooltip: {
    if (!daemonReady) return strings.t("bar.tooltip.offline")
    var workStr = Shared.formatDuration(workSec)
    var playStr = Shared.formatDuration(playSec)
    if (isAfk) {
      return strings.t("bar.tooltip.afk")
        .arg(modeBadgeText)
        .arg(workStr)
        .arg(playStr)
    }
    var app = Shared.neutralizeMarkup(activeAppName || strings.t("panel.noActiveWindow"))
    var cat = Shared.neutralizeMarkup(activeCategory || strings.t("focus.uncategorized"))
    return strings.t("bar.tooltip.active")
      .arg(modeBadgeText)
      .arg(app)
      .arg(cat)
      .arg(workStr)
      .arg(playStr)
  }

  function groupTint(group) {
    var g = String(group || "neutral").toLowerCase()
    if (g === "work" || g === "productivity") return root.workAccent
    if (g === "play") return root.playAccent
    return root.dim
  }

  function launchDashboard() {
    if (root.fg) root.fg.openDashboard()
    root.close()
  }

  component PillToggle: Rectangle {
    id: pillRoot
    property var items: []
    property string currentKey: ""
    property real itemFontSize: Style.font.caption
    property int itemHeight: Style.space(24)
    property bool compact: false
    signal chosen(string key)

    implicitHeight: itemHeight + Style.space(4)
    implicitWidth: pillRow.implicitWidth + Style.space(4)
    radius: root.pillRadius
    color: root.subtleFill
    border.width: 1
    border.color: root.subtleBorder

    RowLayout {
      id: pillRow
      anchors.fill: parent
      anchors.margins: Style.space(2)
      spacing: Style.space(2)

      Repeater {
        model: pillRoot.items

        Rectangle {
          id: segItem
          required property var modelData
          readonly property bool isSelected: String(modelData.key) === pillRoot.currentKey
          readonly property color itemTint: modelData.tint ? modelData.tint : root.foreground

          Layout.fillWidth: !pillRoot.compact
          Layout.preferredHeight: pillRoot.itemHeight
          implicitWidth: segText.implicitWidth + Style.space(pillRoot.compact ? 14 : 10)
          radius: Math.max(Style.space(4), pillRoot.radius - Style.space(2))
          color: segMouse.pressed
            ? Util.alpha(root.foreground, 0.20)
            : (isSelected
                ? Util.alpha(itemTint, 0.16)
                : (segMouse.containsMouse ? Util.alpha(root.foreground, 0.08) : "transparent"))
          border.width: isSelected ? 1 : 0
          border.color: isSelected ? Util.alpha(itemTint, 0.35) : "transparent"

          Behavior on color {
            ColorAnimation { duration: Style.duration(150) }
          }

          Text {
            id: segText
            anchors.centerIn: parent
            width: Math.min(implicitWidth, Math.max(0, parent.width - Style.space(6)))
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: String(modelData.label || "")
            color: isSelected ? itemTint : root.dim
            font.family: root.fontFamily
            font.pixelSize: pillRoot.itemFontSize
            font.bold: isSelected

            Behavior on color {
              ColorAnimation { duration: Style.duration(150) }
            }
          }

          MouseArea {
            id: segMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: pillRoot.chosen(String(modelData.key))
          }
        }
      }
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (!opened) return
    if (fg) fg.requestSnapshot("today")
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.iconGlyph
    labelText: !vertical && (root.minutesVisible || root.alertLevel === "blocked") ? root.barLabel : ""
    active: root.isAlerting
    useActiveColor: true
    activeColor: root.urgent
    foreground: root.isAlerting ? root.urgent : root.foreground
    dimmed: !root.daemonReady
    tooltipText: root.barTooltip
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) {
        root.minutesVisible = !root.minutesVisible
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
    contentWidth: panel.fittedContentWidth(Style.space(340))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: Style.space(10)

        // ---------- 1. Compact Header ----------
        RowLayout {
          width: parent.width
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: root.iconGlyph
            color: root.isAlerting ? root.urgent : (root.daemonReady ? root.workAccent : root.dim)
            font.family: root.fontFamily
            font.pixelSize: Style.font.title
            opacity: root.daemonReady ? 1.0 : 0.55
          }

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(1)

            Text {
              Layout.fillWidth: true
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("panel.title")
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.subtitle
              font.bold: true
            }

            Text {
              Layout.fillWidth: true
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: root.headerSubtitle
              color: !root.daemonReady
                ? root.urgent
                : (root.isAfk ? root.warningColor : root.mutedText)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }

          Button {
            iconText: root.dashboardGlyph
            iconSize: Style.font.bodySmall
            text: strings.t("panel.dashboard")
            fontSize: Style.font.caption
            foreground: root.accent
            bordered: true
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            tooltipText: Shared.neutralizeMarkup(strings.t("panel.openDashboard"))
            onClicked: root.launchDashboard()
          }
        }

        // ---------- 2. Alert Banner (conditional) ----------
        Rectangle {
          visible: root.isAlerting
          width: parent.width
          implicitHeight: alertRow.implicitHeight + Style.space(14)
          height: visible ? implicitHeight : 0
          radius: root.cardRadius
          color: Util.alpha(root.alertTint, 0.14)
          border.width: 1
          border.color: Util.alpha(root.alertTint, 0.45)

          RowLayout {
            id: alertRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.margins: Style.space(8)
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              text: root.alertGlyph
              color: root.alertTint
              font.family: root.fontFamily
              font.pixelSize: Style.font.subtitle
            }

            Text {
              Layout.fillWidth: true
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: root.alertLevel === "blocked"
                ? strings.t("alert.blocked").arg(root.alertInfo.ruleName || strings.t("alert.limit"))
                : strings.t("alert.warn")
                    .arg(root.alertInfo.ruleName || strings.t("alert.limit"))
                    .arg(Shared.formatDuration(root.alertInfo.remainingSec))
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              font.bold: true
            }

            Button {
              text: strings.t("alert.snooze5")
              fontSize: Style.font.caption
              foreground: root.alertTint
              bordered: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: {
                if (root.fg) root.fg.snoozeRule(root.alertInfo.ruleId, 5)
              }
            }
          }
        }

        // ---------- 3. Today Summary Card ----------
        Rectangle {
          width: parent.width
          implicitHeight: summaryCol.implicitHeight + root.cardPad * 2
          height: implicitHeight
          radius: root.cardRadius
          color: root.cardFill
          border.width: 1
          border.color: root.cardBorder

          Column {
            id: summaryCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: root.cardPad
            spacing: Style.space(9)

            // Big Productivity % (left) + Play Bank remaining (right)
            RowLayout {
              width: parent.width
              spacing: Style.space(8)

              ColumnLayout {
                Layout.fillWidth: true
                spacing: Style.space(1)

                Text {
                  textFormat: Text.PlainText
                  text: root.trackedFocusSec > 0
                    ? Commons.I18n.formatNumber(root.workSharePct) + "%"
                    : "—"
                  color: root.trackedFocusSec > 0 ? root.workAccent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.title
                  font.bold: true
                }

                Text {
                  textFormat: Text.PlainText
                  text: strings.t("summary.productive")
                  color: root.mutedText
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }

              ColumnLayout {
                Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                spacing: Style.space(1)

                Text {
                  Layout.alignment: Qt.AlignRight
                  textFormat: Text.PlainText
                  text: root.playBankEnabled
                    ? Shared.formatDuration(root.playBankRemSec)
                    : strings.t("summary.playBankOff")
                  color: root.playBankTint
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.title
                  font.bold: true
                }

                Text {
                  Layout.alignment: Qt.AlignRight
                  textFormat: Text.PlainText
                  text: strings.t("summary.playBank")
                  color: root.mutedText
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }

            // Rounded dual-color Productivity vs Play bar
            Rectangle {
              id: balanceTrack
              width: parent.width
              height: Style.space(7)
              radius: height / 2
              color: Util.alpha(root.foreground, 0.08)
              clip: true

              Rectangle {
                id: workBar
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: root.trackedFocusSec > 0 ? parent.width * root.workRatio : 0
                radius: parent.radius
                color: root.workAccent

                Behavior on width {
                  NumberAnimation {
                    duration: Style.duration(180)
                    easing.type: Easing.OutCubic
                  }
                }
              }

              Rectangle {
                id: playBar
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: root.trackedFocusSec > 0 ? parent.width * root.playRatio : 0
                radius: parent.radius
                color: root.playAccent

                Behavior on width {
                  NumberAnimation {
                    duration: Style.duration(180)
                    easing.type: Easing.OutCubic
                  }
                }
              }
            }

            // Compact bottom totals
            RowLayout {
              width: parent.width
              spacing: Style.space(8)

              Row {
                spacing: Style.space(5)

                Rectangle {
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(6)
                  height: Style.space(6)
                  radius: width / 2
                  color: root.workAccent
                }

                Text {
                  textFormat: Text.PlainText
                  text: strings.t("summary.workTotal").arg(Shared.formatDuration(root.workSec))
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }

              Item { Layout.fillWidth: true }

              Row {
                spacing: Style.space(5)

                Rectangle {
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(6)
                  height: Style.space(6)
                  radius: width / 2
                  color: root.playAccent
                }

                Text {
                  textFormat: Text.PlainText
                  text: strings.t("summary.playTotal").arg(Shared.formatDuration(root.playSec))
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }
          }
        }

        // ---------- 4. Now Focusing Card ----------
        Rectangle {
          width: parent.width
          implicitHeight: focusCol.implicitHeight + root.cardPad * 2
          height: implicitHeight
          radius: root.cardRadius
          color: root.cardFill
          border.width: 1
          border.color: root.cardBorder

          Column {
            id: focusCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: root.cardPad
            spacing: Style.space(8)

            // Active app + category pill
            RowLayout {
              width: parent.width
              spacing: Style.space(8)

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                elide: Text.ElideRight
                text: {
                  if (!root.daemonReady) return strings.t("panel.offline")
                  if (root.isAfk) return strings.t("panel.afk")
                  return root.activeAppName || strings.t("panel.noActiveWindow")
                }
                color: root.hasActiveApp ? root.foreground : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
              }

              Rectangle {
                visible: root.hasActiveApp && root.activeCategory !== ""
                readonly property color pillTint: root.groupTint(root.activeGroup)
                implicitWidth: catLabel.implicitWidth + Style.space(12)
                implicitHeight: catLabel.implicitHeight + Style.space(6)
                radius: root.pillRadius
                color: Util.alpha(pillTint, 0.14)
                border.width: 1
                border.color: Util.alpha(pillTint, 0.32)

                Text {
                  id: catLabel
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: root.activeCategory
                  color: parent.pillTint
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }
              }
            }

            // Elided single-line window title
            Text {
              visible: root.hasActiveApp && root.activeWindowTitle !== ""
              width: parent.width
              textFormat: Text.PlainText
              elide: Text.ElideRight
              maximumLineCount: 1
              text: root.activeWindowTitle
              color: root.mutedText
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            // 3-segment override pill (Productivity | Play | Auto)
            PillToggle {
              visible: root.hasActiveApp
              width: parent.width
              currentKey: root.activeOverride === "productivity" ? "work" : root.activeOverride
              itemHeight: Style.space(24)
              itemFontSize: Style.font.caption
              items: [
                { key: "work", label: strings.t("override.work"), tint: root.workAccent },
                { key: "play", label: strings.t("override.play"), tint: root.playAccent },
                { key: "auto", label: strings.t("override.auto"), tint: root.foreground }
              ]
              onChosen: function(key) {
                if (root.fg) root.fg.setOverride(key)
              }
            }

            // Study Session active row
            Rectangle {
              visible: root.hasActiveApp && root.hasStudySession
              width: parent.width
              implicitHeight: studyActiveRow.implicitHeight + Style.space(10)
              height: visible ? implicitHeight : 0
              radius: root.pillRadius
              color: Util.alpha(root.workAccent, 0.12)
              border.width: 1
              border.color: Util.alpha(root.workAccent, 0.35)

              RowLayout {
                id: studyActiveRow
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Style.space(9)
                anchors.rightMargin: Style.space(6)
                spacing: Style.space(6)

                Text {
                  Layout.fillWidth: true
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  text: strings.t("study.active").arg(Shared.formatDuration(root.studyRemainingSec))
                  color: root.workAccent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Button {
                  text: strings.t("study.end")
                  fontSize: Style.font.caption
                  foreground: root.workAccent
                  bordered: true
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(2)
                  onClicked: {
                    if (root.fg) root.fg.setAppOverride(root.activeAppName, "auto", 0)
                  }
                }
              }
            }

            // Start 1h Study Session button
            Rectangle {
              visible: root.hasActiveApp && !root.hasStudySession
              width: parent.width
              height: visible ? Style.space(28) : 0
              radius: root.pillRadius
              color: studyBtnMouse.pressed
                ? Util.alpha(root.workAccent, 0.22)
                : (studyBtnMouse.containsMouse
                    ? Util.alpha(root.workAccent, 0.13)
                    : root.subtleFill)
              border.width: 1
              border.color: studyBtnMouse.containsMouse
                ? Util.alpha(root.workAccent, 0.38)
                : root.subtleBorder

              Behavior on color {
                ColorAnimation { duration: Style.duration(150) }
              }

              Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: strings.t("study.start")
                color: studyBtnMouse.containsMouse ? root.workAccent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true

                Behavior on color {
                  ColorAnimation { duration: Style.duration(150) }
                }
              }

              MouseArea {
                id: studyBtnMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                  if (root.fg) root.fg.setAppOverride(root.activeAppName, "productivity", 60)
                }
              }
            }
          }
        }

        // ---------- 5. Minimal Footer Bar ----------
        PanelSeparator {
          width: parent.width
          foreground: root.foreground
        }

        RowLayout {
          width: parent.width
          spacing: Style.space(8)

          PillToggle {
            compact: true
            currentKey: root.enforcementMode
            itemHeight: Style.space(22)
            itemFontSize: Style.font.caption
            items: [
              { key: "enforce", label: strings.t("panel.mode.enforce"), tint: root.accent },
              { key: "remind", label: strings.t("panel.mode.remind"), tint: root.warningColor }
            ]
            onChosen: function(key) {
              if (root.fg) root.fg.setEnforcement(key)
            }
          }

          Item { Layout.fillWidth: true }

          Item {
            implicitWidth: analyticsLink.implicitWidth + Style.space(4)
            implicitHeight: analyticsLink.implicitHeight + Style.space(6)

            Text {
              id: analyticsLink
              anchors.centerIn: parent
              textFormat: Text.PlainText
              text: strings.t("footer.analytics").arg(Commons.I18n.rightToLeft ? "←" : "→")
              color: analyticsMouse.containsMouse ? root.accent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: analyticsMouse.containsMouse

              Behavior on color {
                ColorAnimation { duration: Style.duration(150) }
              }
            }

            MouseArea {
              id: analyticsMouse
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.launchDashboard()
            }
          }
        }
      }
    }
  }
}
