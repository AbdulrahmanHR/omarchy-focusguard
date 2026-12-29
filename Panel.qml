import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Shared.js" as Shared

// FocusGuard bar widget & keyboard-driven panel.
// Zero background timers: snapshots are requested only when opened or when the
// user switches range/mutates rules.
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

  property string activeTab: "overview"
  property string activeRange: "today"

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  readonly property color warningColor: Commons.Color.warning
  readonly property color dim: Util.alpha(foreground, 0.68)
  readonly property color mutedText: Util.alpha(foreground, 0.52)
  readonly property color cardFill: Util.alpha(foreground, 0.045)
  readonly property color cardBorder: Util.alpha(foreground, 0.09)
  readonly property color subtleFill: Util.alpha(foreground, 0.06)
  readonly property color subtleBorder: Util.alpha(foreground, 0.1)
  readonly property color rowDivider: Util.alpha(foreground, 0.06)
  readonly property color workColor: Commons.Color.accent
  readonly property color playColor: Commons.Color.urgent
  readonly property color neutralColor: Util.alpha(foreground, 0.35)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property int cardRadius: Math.max(Style.cornerRadius, Style.space(8))
  readonly property int pillRadius: Math.max(Style.cornerRadius, Style.space(6))
  readonly property int cardPad: Style.space(10)

  readonly property string iconGlyph: "󰒘"
  readonly property string dashboardGlyph: "󰊓"
  readonly property string alertGlyph: "󰀦"
  readonly property string checkGlyph: "󰄬"

  readonly property bool daemonReady: fg ? Boolean(fg.daemonReady) : false
  readonly property bool isAfk: fg ? Boolean(fg.afk) : false
  readonly property string enforcementMode: fg && fg.enforcementMode ? String(fg.enforcementMode) : "enforce"
  readonly property var activeInfo: fg && fg.active ? fg.active : ({ app: "", title: "", category: "", group: "neutral", override: "auto", appOverride: null })
  readonly property var todayInfo: fg && fg.today ? fg.today : ({ workSec: 0, playSec: 0, neutralSec: 0, afkSec: 0, playBankRemainingSec: 0, playBankEarnedSec: 0, playBankEnabled: true })
  readonly property var alertInfo: fg && fg.alert ? fg.alert : ({ level: "none", ruleId: "", ruleName: "", remainingSec: 0 })
  readonly property var snapInfo: fg && fg.snapshot ? fg.snapshot : ({ range: "today", summary: ({}), categories: [], topApps: [], topTitles: [], hourly: [], limits: [], configPath: "" })
  readonly property string lastExportPath: fg && fg.lastExportPath ? String(fg.lastExportPath) : ""

  readonly property string alertLevel: String(alertInfo.level || "none")
  readonly property bool isAlerting: alertLevel === "warn" || alertLevel === "blocked"

  readonly property int workSec: Number(todayInfo.workSec || 0)
  readonly property int playSec: Number(todayInfo.playSec || 0)
  readonly property int neutralSec: Number(todayInfo.neutralSec || 0)
  readonly property int afkSec: Number(todayInfo.afkSec || 0)
  readonly property int trackedFocusSec: workSec + playSec
  readonly property int workSharePct: Shared.safePercent(workSec, trackedFocusSec)
  readonly property int playSharePct: trackedFocusSec > 0 ? (100 - workSharePct) : 0

  readonly property int playBankRemSec: Math.max(0, Number(todayInfo.playBankRemainingSec || 0))
  readonly property int playBankEarnedSec: Math.max(0, Number(todayInfo.playBankEarnedSec || 0))
  readonly property real playBankRatio: playBankEarnedSec > 0
    ? Math.max(0, Math.min(1, playBankRemSec / playBankEarnedSec))
    : (playBankRemSec > 0 ? 1 : 0)
  readonly property color playBankTint: {
    if (!todayInfo.playBankEnabled) return root.dim
    if (playBankRemSec <= 0) return root.urgent
    if (playBankEarnedSec > 0 && playBankRatio < 0.2) return root.warningColor
    return root.accent
  }

  readonly property var categoriesList: Array.isArray(snapInfo.categories) ? snapInfo.categories : []
  readonly property var topAppsList: Array.isArray(snapInfo.topApps) ? snapInfo.topApps.slice(0, 6) : []
  readonly property var topTitlesList: Array.isArray(snapInfo.topTitles) ? snapInfo.topTitles.slice(0, 5) : []
  readonly property var limitsList: Array.isArray(snapInfo.limits) ? snapInfo.limits : []

  readonly property int maxCategorySec: {
    var m = 1
    for (var i = 0; i < categoriesList.length; i++) {
      var s = Number(categoriesList[i].seconds || categoriesList[i].durationSec || 0)
      if (s > m) m = s
    }
    return m
  }

  readonly property string barLabel: {
    if (!daemonReady) return ""
    if (alertLevel === "blocked") return strings.t("bar.blocked")
    if (alertLevel === "warn") return Shared.formatDuration(alertInfo.remainingSec)
    if (todayInfo.playBankEnabled) return Shared.formatDuration(todayInfo.playBankRemainingSec)
    if (trackedFocusSec > 0) return Commons.I18n.formatNumber(workSharePct) + "%"
    return ""
  }

  readonly property string modeBadgeText: enforcementMode === "remind"
    ? strings.t("panel.mode.remind")
    : strings.t("panel.mode.enforce")

  readonly property string heroMeta: {
    if (!daemonReady) return strings.t("panel.offline")
    if (isAfk) return strings.t("panel.afk")
    var app = String(activeInfo.app || "").trim()
    var cat = String(activeInfo.category || "").trim()
    if (!app) return strings.t("panel.noActiveWindow")
    return cat ? (app + " · " + cat) : app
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
    var app = Shared.neutralizeMarkup(activeInfo.app || strings.t("panel.noActiveWindow"))
    var cat = Shared.neutralizeMarkup(activeInfo.category || "Uncategorized")
    return strings.t("bar.tooltip.active")
      .arg(modeBadgeText)
      .arg(app)
      .arg(cat)
      .arg(workStr)
      .arg(playStr)
  }

  function categoryColor(group) {
    var g = String(group || "neutral").toLowerCase()
    if (g === "work") return root.workColor
    if (g === "play") return root.playColor
    return root.neutralColor
  }

  function selectRange(rangeName) {
    var next = (rangeName === "week" || rangeName === "7d") ? "week" : "today"
    root.activeRange = next
    if (root.fg) root.fg.requestSnapshot(next)
  }

  function formatRulePattern(rule) {
    if (!rule) return ""
    if (rule.pattern && typeof rule.pattern === "string") {
      return rule.matchType ? (String(rule.matchType) + ": " + rule.pattern) : rule.pattern
    }
    if (rule.match && typeof rule.match === "string") return rule.match
    if (Array.isArray(rule.apps) && rule.apps.length > 0) return rule.apps.join(", ")
    if (rule.category) return String(rule.category)
    if (rule.group) return String(rule.group)
    return ""
  }

  component SegmentedControl: Rectangle {
    id: segRoot
    property var items: []
    property string currentKey: ""
    property real itemFontSize: Style.font.bodySmall
    property int itemHeight: Style.space(28)
    property bool compact: false
    signal chosen(string key)

    implicitHeight: itemHeight + Style.space(6)
    implicitWidth: segRow.implicitWidth + Style.space(6)
    radius: root.pillRadius
    color: root.subtleFill
    border.width: 1
    border.color: root.subtleBorder

    RowLayout {
      id: segRow
      anchors.fill: parent
      anchors.margins: Style.space(3)
      spacing: Style.space(3)

      Repeater {
        model: segRoot.items

        Rectangle {
          id: segItem
          required property var modelData
          readonly property bool isSelected: String(modelData.key) === segRoot.currentKey
          readonly property color itemTint: modelData.tint ? modelData.tint : root.foreground

          Layout.fillWidth: !segRoot.compact
          Layout.preferredHeight: segRoot.itemHeight
          implicitWidth: segText.implicitWidth + Style.space(segRoot.compact ? 14 : 10)
          radius: Math.max(Style.space(4), segRoot.radius - Style.space(2))
          color: segMouse.pressed
            ? Util.alpha(root.foreground, 0.2)
            : (isSelected
                ? Util.alpha(root.foreground, 0.14)
                : (segMouse.containsMouse ? Util.alpha(root.foreground, 0.08) : "transparent"))

          Behavior on color {
            ColorAnimation { duration: Style.duration(150) }
          }

          Text {
            id: segText
            anchors.centerIn: parent
            width: Math.min(implicitWidth, Math.max(0, parent.width - Style.space(8)))
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: String(modelData.label || "")
            color: isSelected ? itemTint : root.dim
            font.family: root.fontFamily
            font.pixelSize: segRoot.itemFontSize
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
            onClicked: segRoot.chosen(String(modelData.key))
          }
        }
      }
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (!opened) return
    if (fg) fg.requestSnapshot(activeRange)
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.iconGlyph
    labelText: !vertical ? root.barLabel : ""
    active: root.isAlerting
    useActiveColor: true
    activeColor: root.urgent
    foreground: root.isAlerting ? root.urgent : root.foreground
    dimmed: !root.daemonReady
    tooltipText: root.barTooltip
    onPressed: function(buttonCode) { root.toggle() }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(600))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          x: 1
          width: panelFlick.width - 2
          spacing: Style.space(10)

          // ---------- Hero + Inline Dashboard Action ----------
          PanelHero {
            id: hero
            width: parent.width
            title: strings.t("panel.title")
            meta: root.heroMeta
            detail: root.modeBadgeText
            foreground: root.foreground
            fontFamily: root.fontFamily
            iconOpacity: root.daemonReady ? 1.0 : 0.5
            iconComponent: Component {
              Text {
                textFormat: Text.PlainText
                text: root.iconGlyph
                color: root.isAlerting ? root.urgent : (root.daemonReady ? root.foreground : root.dim)
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
              }
            }
            trailingControl: Component {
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
                onClicked: {
                  if (root.fg) root.fg.openDashboard()
                  root.close()
                }
              }
            }
          }

          // ---------- Segmented Tab Bar ----------
          SegmentedControl {
            width: parent.width
            currentKey: root.activeTab
            itemFontSize: Style.font.bodySmall
            itemHeight: Style.space(28)
            items: [
              { key: "overview", label: strings.t("tab.overview") },
              { key: "activity", label: strings.t("tab.activity") },
              { key: "limits", label: strings.t("tab.limits") }
            ]
            onChosen: function(key) {
              root.activeTab = key
              if ((key === "activity" || key === "limits") && root.fg) {
                root.fg.requestSnapshot(root.activeRange)
              }
            }
          }

          // ==================================================================
          // TAB 1: OVERVIEW
          // ==================================================================
          Column {
            visible: root.activeTab === "overview"
            width: parent.width
            spacing: Style.space(10)

            // Active Alert Banner
            Rectangle {
              visible: root.isAlerting
              width: parent.width
              height: alertRow.implicitHeight + Style.space(16)
              radius: root.cardRadius
              color: Util.alpha(root.urgent, 0.14)
              border.width: 1
              border.color: Util.alpha(root.urgent, 0.45)

              RowLayout {
                id: alertRow
                anchors.fill: parent
                anchors.margins: Style.space(8)
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  text: root.alertGlyph
                  color: root.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.title
                }

                Text {
                  Layout.fillWidth: true
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  color: root.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.bold: true
                  text: root.alertLevel === "blocked"
                    ? strings.t("overview.alert.blocked").arg(String(root.alertInfo.ruleName || ""))
                    : strings.t("overview.alert.warn")
                        .arg(String(root.alertInfo.ruleName || ""))
                        .arg(Shared.formatDuration(root.alertInfo.remainingSec))
                }

                Button {
                  text: strings.t("overview.snooze5")
                  fontSize: Style.font.caption
                  foreground: root.foreground
                  bordered: true
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(4)
                  onClicked: {
                    if (root.fg) root.fg.snoozeRule(root.alertInfo.ruleId, 5)
                  }
                }
              }
            }

            // Productivity vs Play Card
            Rectangle {
              width: parent.width
              height: balanceCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: balanceCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(10)

                // Card header + prominent % headline
                RowLayout {
                  width: parent.width
                  spacing: Style.space(8)

                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: strings.t("overview.balance")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: strings.t("overview.workShare").arg(Commons.I18n.formatNumber(root.workSharePct))
                    color: root.trackedFocusSec > 0 ? root.workColor : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.subtitle
                    font.bold: true
                  }
                }

                // 2-column Productivity & Play metric tiles
                RowLayout {
                  width: parent.width
                  spacing: Style.space(8)

                  Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: workTileCol.implicitHeight + Style.space(14)
                    radius: root.pillRadius
                    color: Util.alpha(root.workColor, 0.08)
                    border.width: 1
                    border.color: Util.alpha(root.workColor, 0.22)

                    Column {
                      id: workTileCol
                      anchors.fill: parent
                      anchors.margins: Style.space(8)
                      spacing: Style.space(2)

                      Row {
                        spacing: Style.space(5)

                        Rectangle {
                          width: Style.space(6)
                          height: Style.space(6)
                          radius: width / 2
                          color: root.workColor
                          anchors.verticalCenter: parent.verticalCenter
                        }

                        Text {
                          textFormat: Text.PlainText
                          text: strings.t("overview.work")
                          color: root.dim
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(root.workSec)
                        color: root.workColor
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.heading
                        font.bold: true
                      }
                    }
                  }

                  Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: playTileCol.implicitHeight + Style.space(14)
                    radius: root.pillRadius
                    color: Util.alpha(root.playColor, 0.08)
                    border.width: 1
                    border.color: Util.alpha(root.playColor, 0.22)

                    Column {
                      id: playTileCol
                      anchors.fill: parent
                      anchors.margins: Style.space(8)
                      spacing: Style.space(2)

                      Row {
                        spacing: Style.space(5)

                        Rectangle {
                          width: Style.space(6)
                          height: Style.space(6)
                          radius: width / 2
                          color: root.playColor
                          anchors.verticalCenter: parent.verticalCenter
                        }

                        Text {
                          textFormat: Text.PlainText
                          text: strings.t("overview.play")
                          color: root.dim
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(root.playSec)
                        color: root.playColor
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.heading
                        font.bold: true
                      }
                    }
                  }
                }

                // Stacked proportion bar
                Rectangle {
                  id: splitBar
                  width: parent.width
                  height: Style.space(8)
                  radius: height / 2
                  color: Util.alpha(root.foreground, 0.1)
                  clip: true

                  Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: root.trackedFocusSec > 0 ? parent.width * root.workSharePct / 100 : 0
                    color: root.workColor
                    Behavior on width {
                      NumberAnimation {
                        duration: Style.duration(180)
                        easing.type: Easing.Bezier
                        easing.bezierCurve: Style.easeOut
                      }
                    }
                  }

                  Rectangle {
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: root.trackedFocusSec > 0 ? parent.width * root.playSharePct / 100 : 0
                    color: root.playColor
                    Behavior on width {
                      NumberAnimation {
                        duration: Style.duration(180)
                        easing.type: Easing.Bezier
                        easing.bezierCurve: Style.easeOut
                      }
                    }
                  }
                }

                // Compact muted Neutral & AFK pill footers
                RowLayout {
                  width: parent.width
                  spacing: Style.space(6)

                  Rectangle {
                    implicitWidth: neutralPillRow.implicitWidth + Style.space(12)
                    implicitHeight: neutralPillRow.implicitHeight + Style.space(6)
                    radius: height / 2
                    color: root.subtleFill
                    border.width: 1
                    border.color: root.subtleBorder

                    Row {
                      id: neutralPillRow
                      anchors.centerIn: parent
                      spacing: Style.space(5)

                      Text {
                        textFormat: Text.PlainText
                        text: strings.t("overview.neutral")
                        color: root.mutedText
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(root.neutralSec)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }
                    }
                  }

                  Rectangle {
                    implicitWidth: afkPillRow.implicitWidth + Style.space(12)
                    implicitHeight: afkPillRow.implicitHeight + Style.space(6)
                    radius: height / 2
                    color: root.subtleFill
                    border.width: 1
                    border.color: root.subtleBorder

                    Row {
                      id: afkPillRow
                      anchors.centerIn: parent
                      spacing: Style.space(5)

                      Text {
                        textFormat: Text.PlainText
                        text: strings.t("overview.afk")
                        color: root.mutedText
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(root.afkSec)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }
                    }
                  }

                  Item { Layout.fillWidth: true }
                }
              }
            }

            // Play Bank Card
            Rectangle {
              width: parent.width
              height: playBankCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: playBankCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(6)

                RowLayout {
                  width: parent.width
                  spacing: Style.space(8)

                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: strings.t("overview.playBank")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: root.todayInfo.playBankEnabled
                      ? strings.t("overview.playBank.remaining").arg(Shared.formatDuration(root.playBankRemSec))
                      : strings.t("overview.playBank.disabled")
                    color: root.playBankTint
                    font.family: root.fontFamily
                    font.pixelSize: root.todayInfo.playBankEnabled ? Style.font.subtitle : Style.font.caption
                    font.bold: true
                  }
                }

                // Play Bank progress bar
                Rectangle {
                  visible: Boolean(root.todayInfo.playBankEnabled)
                  width: parent.width
                  height: Style.space(6)
                  radius: height / 2
                  color: Util.alpha(root.foreground, 0.1)
                  clip: true

                  Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: parent.width * root.playBankRatio
                    radius: parent.radius
                    color: root.playBankTint

                    Behavior on width {
                      NumberAnimation {
                        duration: Style.duration(180)
                        easing.type: Easing.Bezier
                        easing.bezierCurve: Style.easeOut
                      }
                    }

                    Behavior on color {
                      ColorAnimation { duration: Style.duration(150) }
                    }
                  }
                }

                Text {
                  visible: Boolean(root.todayInfo.playBankEnabled)
                  width: parent.width
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  text: strings.t("overview.playBank.earned").arg(Shared.formatDuration(root.playBankEarnedSec))
                  color: root.mutedText
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }

            // Active Window Card
            Rectangle {
              width: parent.width
              height: activeCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: activeCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(8)

                RowLayout {
                  width: parent.width
                  spacing: Style.space(6)

                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: strings.t("overview.activeWindow")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  // Category tag pill
                  Rectangle {
                    readonly property color tagColor: root.categoryColor(root.activeInfo.group)
                    implicitWidth: catTagText.implicitWidth + Style.space(12)
                    implicitHeight: catTagText.implicitHeight + Style.space(4)
                    radius: height / 2
                    color: Util.alpha(tagColor, 0.14)
                    border.width: 1
                    border.color: Util.alpha(tagColor, 0.35)

                    Text {
                      id: catTagText
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: String(root.activeInfo.category || "Uncategorized")
                      color: parent.tagColor
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      font.bold: true
                    }
                  }
                }

                // App name + elided window title
                Column {
                  width: parent.width
                  spacing: Style.space(2)

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: root.activeInfo.app ? String(root.activeInfo.app) : strings.t("panel.noActiveWindow")
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    font.bold: true
                  }

                  Text {
                    visible: String(root.activeInfo.title || "") !== ""
                    width: parent.width
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: String(root.activeInfo.title || "")
                    color: root.mutedText
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                // Segmented override chips
                SegmentedControl {
                  width: parent.width
                  currentKey: String(root.activeInfo.override || "auto")
                  itemFontSize: Style.font.caption
                  itemHeight: Style.space(24)
                  items: [
                    { key: "work", label: strings.t("overview.override.work"), tint: root.workColor },
                    { key: "play", label: strings.t("overview.override.play"), tint: root.playColor },
                    { key: "auto", label: strings.t("overview.override.auto"), tint: root.foreground }
                  ]
                  onChosen: function(key) {
                    if (root.fg) root.fg.setOverride(key)
                  }
                }

                // Study Session (per-app productivity override)
                Rectangle {
                  readonly property bool isStudyActive: String(root.activeInfo.app || "") !== ""
                    && Boolean(root.activeInfo.appOverride)
                    && String(root.activeInfo.appOverride.group || "") === "work"
                  visible: isStudyActive
                  width: parent.width
                  height: studyRow.implicitHeight + Style.space(10)
                  radius: root.pillRadius
                  color: Util.alpha(root.accent, 0.12)
                  border.width: 1
                  border.color: Util.alpha(root.accent, 0.32)

                  RowLayout {
                    id: studyRow
                    anchors.fill: parent
                    anchors.margins: Style.space(5)
                    spacing: Style.space(6)

                    Text {
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      elide: Text.ElideRight
                      color: root.accent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      font.bold: true
                      text: strings.t("overview.studySession.active")
                        .arg(String(root.activeInfo.app || ""))
                        .arg(Shared.formatDuration(root.activeInfo.appOverride ? root.activeInfo.appOverride.remainingSec : 0))
                    }

                    Button {
                      text: strings.t("overview.studySession.clear")
                      fontSize: Style.font.caption
                      foreground: root.foreground
                      bordered: true
                      horizontalPadding: Style.space(8)
                      verticalPadding: Style.space(3)
                      onClicked: if (root.fg) root.fg.setAppOverride(root.activeInfo.app, "auto", 0)
                    }
                  }
                }

                Button {
                  visible: String(root.activeInfo.app || "") !== ""
                    && !(Boolean(root.activeInfo.appOverride) && String(root.activeInfo.appOverride.group || "") === "work")
                  width: parent.width
                  text: strings.t("overview.studySession").arg(String(root.activeInfo.app || ""))
                  fontSize: Style.font.caption
                  foreground: root.foreground
                  bordered: true
                  verticalPadding: Style.space(5)
                  onClicked: if (root.fg) root.fg.setAppOverride(root.activeInfo.app, "productivity", 60)
                }
              }
            }

            // Global Enforcement Switcher Card
            Rectangle {
              width: parent.width
              height: enforceCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: enforceCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(6)

                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: strings.t("overview.enforcement")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                SegmentedControl {
                  width: parent.width
                  currentKey: root.enforcementMode
                  itemFontSize: Style.font.bodySmall
                  itemHeight: Style.space(26)
                  items: [
                    { key: "enforce", label: strings.t("overview.enforcement.enforce"), tint: root.foreground },
                    { key: "remind", label: strings.t("overview.enforcement.remind"), tint: root.foreground }
                  ]
                  onChosen: function(key) {
                    if (root.fg) root.fg.setEnforcement(key)
                  }
                }
              }
            }
          }

          // ==================================================================
          // TAB 2: ACTIVITY (ActivityWatch-style)
          // ==================================================================
          Column {
            visible: root.activeTab === "activity"
            width: parent.width
            spacing: Style.space(10)

            // Section header + right-aligned Today | 7 Days switcher
            RowLayout {
              width: parent.width
              spacing: Style.space(8)

              PanelSectionHeader {
                Layout.fillWidth: true
                text: strings.t("activity.categories")
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              SegmentedControl {
                compact: true
                currentKey: root.activeRange
                itemFontSize: Style.font.caption
                itemHeight: Style.space(22)
                items: [
                  { key: "today", label: strings.t("activity.range.today") },
                  { key: "week", label: strings.t("activity.range.7d") }
                ]
                onChosen: function(key) { root.selectRange(key) }
              }
            }

            // Categories Breakdown Card
            Rectangle {
              width: parent.width
              height: catsCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: catsCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(8)

                Text {
                  visible: root.categoriesList.length === 0
                  width: parent.width
                  textFormat: Text.PlainText
                  text: strings.t("activity.empty")
                  color: root.mutedText
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                Repeater {
                  model: root.categoriesList

                  Column {
                    required property var modelData
                    readonly property int durSec: Number(modelData.seconds || modelData.durationSec || 0)
                    readonly property real frac: Math.max(0.03, Math.min(1.0, durSec / root.maxCategorySec))
                    width: parent.width
                    spacing: Style.space(4)

                    RowLayout {
                      width: parent.width
                      spacing: Style.space(8)

                      Text {
                        Layout.fillWidth: true
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        text: String(modelData.name || modelData.category || "Uncategorized")
                        color: root.foreground
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.bodySmall
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(durSec)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }
                    }

                    Rectangle {
                      width: parent.width
                      height: Style.space(6)
                      radius: height / 2
                      color: Util.alpha(root.foreground, 0.09)
                      clip: true

                      Rectangle {
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: parent.width * frac
                        radius: parent.radius
                        color: root.categoryColor(modelData.group)
                        Behavior on width {
                          NumberAnimation {
                            duration: Style.duration(180)
                            easing.type: Easing.Bezier
                            easing.bezierCurve: Style.easeOut
                          }
                        }
                      }
                    }
                  }
                }
              }
            }

            // Top Apps Card
            Rectangle {
              visible: root.topAppsList.length > 0
              width: parent.width
              height: appsCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: appsCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(6)

                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: strings.t("activity.topApps")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Repeater {
                  model: root.topAppsList

                  Column {
                    required property var modelData
                    required property int index
                    width: parent.width
                    spacing: Style.space(6)

                    Rectangle {
                      visible: index > 0
                      width: parent.width
                      height: 1
                      color: root.rowDivider
                    }

                    RowLayout {
                      width: parent.width
                      spacing: Style.space(8)

                      Column {
                        Layout.fillWidth: true
                        spacing: Style.space(1)

                        Text {
                          width: parent.width
                          textFormat: Text.PlainText
                          elide: Text.ElideRight
                          text: String(modelData.app || modelData.name || "")
                          color: root.foreground
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.bodySmall
                        }

                        Text {
                          visible: String(modelData.category || "") !== ""
                          width: parent.width
                          textFormat: Text.PlainText
                          elide: Text.ElideRight
                          text: String(modelData.category || "")
                          color: root.categoryColor(modelData.group)
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(modelData.seconds || modelData.durationSec || 0)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }
                    }
                  }
                }
              }
            }

            // Top Window Titles Card
            Rectangle {
              visible: root.topTitlesList.length > 0
              width: parent.width
              height: titlesCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: titlesCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(6)

                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: strings.t("activity.topTitles")
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Repeater {
                  model: root.topTitlesList

                  Column {
                    required property var modelData
                    required property int index
                    width: parent.width
                    spacing: Style.space(5)

                    Rectangle {
                      visible: index > 0
                      width: parent.width
                      height: 1
                      color: root.rowDivider
                    }

                    RowLayout {
                      width: parent.width
                      spacing: Style.space(8)

                      Text {
                        Layout.fillWidth: true
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        text: String(modelData.title || "")
                        color: root.foreground
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }

                      Text {
                        textFormat: Text.PlainText
                        text: Shared.formatDuration(modelData.seconds || modelData.durationSec || 0)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }
                    }
                  }
                }
              }
            }

            // Export Row
            Column {
              width: parent.width
              spacing: Style.space(6)

              RowLayout {
                width: parent.width
                spacing: Style.space(6)

                Button {
                  Layout.fillWidth: true
                  text: strings.t("activity.export.aw")
                  fontSize: Style.font.caption
                  foreground: root.foreground
                  bordered: true
                  verticalPadding: Style.space(6)
                  onClicked: if (root.fg) root.fg.exportData("aw-json", root.activeRange)
                }

                Button {
                  Layout.fillWidth: true
                  text: strings.t("activity.export.csv")
                  fontSize: Style.font.caption
                  foreground: root.foreground
                  bordered: true
                  verticalPadding: Style.space(6)
                  onClicked: if (root.fg) root.fg.exportData("csv", root.activeRange)
                }
              }

              Rectangle {
                visible: root.lastExportPath !== ""
                width: parent.width
                height: exportBannerRow.implicitHeight + Style.space(10)
                radius: root.pillRadius
                color: Util.alpha(root.accent, 0.1)
                border.width: 1
                border.color: Util.alpha(root.accent, 0.28)

                RowLayout {
                  id: exportBannerRow
                  anchors.fill: parent
                  anchors.margins: Style.space(5)
                  spacing: Style.space(6)

                  Text {
                    textFormat: Text.PlainText
                    text: root.checkGlyph
                    color: root.accent
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    elide: Text.ElideMiddle
                    text: strings.t("activity.exported").arg(root.lastExportPath)
                    color: root.accent
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }
              }
            }
          }

          // ==================================================================
          // TAB 3: LIMITS
          // ==================================================================
          Column {
            visible: root.activeTab === "limits"
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              width: parent.width
              text: strings.t("limits.configured")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Rectangle {
              visible: root.limitsList.length === 0
              width: parent.width
              height: emptyLimitsText.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Text {
                id: emptyLimitsText
                anchors.fill: parent
                anchors.margins: root.cardPad
                textFormat: Text.PlainText
                text: strings.t("limits.empty")
                color: root.mutedText
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }
            }

            Repeater {
              model: root.limitsList

              Rectangle {
                required property var modelData
                readonly property string ruleId: String(modelData.id || "")
                readonly property bool ruleActive: modelData.enabled !== false
                readonly property string ruleMode: String(modelData.mode || "remind")
                readonly property int usedSec: Number(modelData.usedSec || 0)
                readonly property int limitSec: Number(modelData.limitSec || (Number(modelData.dailyMinutes || 0) * 60))
                readonly property int remSec: (modelData.remainingSec !== undefined && modelData.remainingSec !== null)
                  ? Number(modelData.remainingSec)
                  : Math.max(0, limitSec - usedSec)
                readonly property real usageRatio: limitSec > 0 ? Math.max(0, Math.min(1, usedSec / limitSec)) : 0
                readonly property color usageTint: {
                  if (usageRatio >= 1.0) return root.urgent
                  if (usageRatio >= 0.8) return root.warningColor
                  return root.accent
                }

                width: parent.width
                height: ruleCol.implicitHeight + root.cardPad * 2
                radius: root.cardRadius
                color: root.cardFill
                border.width: 1
                border.color: root.cardBorder

                Column {
                  id: ruleCol
                  anchors.fill: parent
                  anchors.margins: root.cardPad
                  spacing: Style.space(8)

                  // Top row: title + match subtitle + On/Off status pill
                  RowLayout {
                    width: parent.width
                    spacing: Style.space(8)

                    Column {
                      Layout.fillWidth: true
                      spacing: Style.space(2)

                      Text {
                        width: parent.width
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        text: String(modelData.name || ruleId)
                        color: ruleActive ? root.foreground : root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.bodySmall
                        font.bold: true
                      }

                      Text {
                        visible: root.formatRulePattern(modelData) !== ""
                        width: parent.width
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        text: root.formatRulePattern(modelData)
                        color: root.mutedText
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }
                    }

                    Rectangle {
                      id: statusPill
                      implicitWidth: statusPillText.implicitWidth + Style.space(16)
                      implicitHeight: statusPillText.implicitHeight + Style.space(8)
                      radius: height / 2
                      color: statusPillMouse.pressed
                        ? Util.alpha(ruleActive ? root.accent : root.foreground, 0.25)
                        : (ruleActive
                            ? Util.alpha(root.accent, statusPillMouse.containsMouse ? 0.22 : 0.14)
                            : Util.alpha(root.foreground, statusPillMouse.containsMouse ? 0.12 : 0.06))
                      border.width: 1
                      border.color: ruleActive ? Util.alpha(root.accent, 0.4) : root.subtleBorder

                      Behavior on color {
                        ColorAnimation { duration: Style.duration(150) }
                      }

                      Text {
                        id: statusPillText
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: ruleActive ? strings.t("limits.toggle.on") : strings.t("limits.toggle.off")
                        color: ruleActive ? root.accent : root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }

                      MouseArea {
                        id: statusPillMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                          if (root.fg) {
                            root.fg.toggleRule(ruleId)
                            root.fg.requestSnapshot(root.activeRange)
                          }
                        }
                      }
                    }
                  }

                  // Timer usage bar + caption
                  Column {
                    width: parent.width
                    spacing: Style.space(4)

                    Rectangle {
                      visible: ruleMode === "timer" && limitSec > 0
                      width: parent.width
                      height: Style.space(5)
                      radius: height / 2
                      color: Util.alpha(root.foreground, 0.09)
                      clip: true

                      Rectangle {
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: parent.width * usageRatio
                        radius: parent.radius
                        color: usageTint

                        Behavior on width {
                          NumberAnimation {
                            duration: Style.duration(180)
                            easing.type: Easing.Bezier
                            easing.bezierCurve: Style.easeOut
                          }
                        }
                      }
                    }

                    Text {
                      width: parent.width
                      textFormat: Text.PlainText
                      elide: Text.ElideRight
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      text: limitSec > 0
                        ? strings.t("limits.usage").arg(Shared.formatDuration(usedSec)).arg(Shared.formatDuration(limitSec))
                          + " · " + strings.t("limits.remaining").arg(Shared.formatDuration(remSec))
                        : strings.t("limits.usageOnly").arg(Shared.formatDuration(usedSec))
                    }
                  }

                  // Segmented Remind | Timer | Block switcher
                  SegmentedControl {
                    width: parent.width
                    currentKey: ruleMode
                    itemFontSize: Style.font.caption
                    itemHeight: Style.space(24)
                    items: [
                      { key: "remind", label: strings.t("limits.mode.remind"), tint: root.foreground },
                      { key: "timer", label: strings.t("limits.mode.timer"), tint: root.accent },
                      { key: "block", label: strings.t("limits.mode.block"), tint: root.urgent }
                    ]
                    onChosen: function(key) {
                      if (root.fg) {
                        root.fg.setRuleMode(ruleId, key)
                        root.fg.requestSnapshot(root.activeRange)
                      }
                    }
                  }
                }
              }
            }

            // Compact Quick Actions Footer Card
            Rectangle {
              width: parent.width
              height: quickCol.implicitHeight + root.cardPad * 2
              radius: root.cardRadius
              color: root.cardFill
              border.width: 1
              border.color: root.cardBorder

              Column {
                id: quickCol
                anchors.fill: parent
                anchors.margins: root.cardPad
                spacing: Style.space(6)

                RowLayout {
                  width: parent.width
                  spacing: Style.space(6)

                  Text {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: strings.t("limits.quickActions")
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Text {
                    visible: String(root.activeInfo.app || "").trim() !== ""
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: String(root.activeInfo.app || "")
                    color: root.mutedText
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                RowLayout {
                  width: parent.width
                  spacing: Style.space(6)

                  Button {
                    visible: String(root.activeInfo.app || "").trim() !== ""
                    Layout.fillWidth: true
                    text: strings.t("limits.quickAddTimer")
                    fontSize: Style.font.caption
                    foreground: root.foreground
                    bordered: true
                    verticalPadding: Style.space(5)
                    tooltipText: Shared.neutralizeMarkup(strings.t("limits.addTimer").arg(String(root.activeInfo.app || "")))
                    onClicked: {
                      if (root.fg) {
                        root.fg.addRuleForApp(root.activeInfo.app, "timer", 30)
                        root.fg.requestSnapshot(root.activeRange)
                      }
                    }
                  }

                  Button {
                    visible: String(root.activeInfo.app || "").trim() !== ""
                    Layout.fillWidth: true
                    text: strings.t("limits.quickBlockApp")
                    fontSize: Style.font.caption
                    foreground: root.urgent
                    bordered: true
                    verticalPadding: Style.space(5)
                    tooltipText: Shared.neutralizeMarkup(strings.t("limits.blockApp").arg(String(root.activeInfo.app || "")))
                    onClicked: {
                      if (root.fg) {
                        root.fg.addRuleForApp(root.activeInfo.app, "block", 0)
                        root.fg.requestSnapshot(root.activeRange)
                      }
                    }
                  }

                  Button {
                    Layout.fillWidth: true
                    text: strings.t("limits.editConfig")
                    fontSize: Style.font.caption
                    foreground: root.foreground
                    bordered: true
                    verticalPadding: Style.space(5)
                    onClicked: {
                      if (root.fg) root.fg.openConfig()
                      root.close()
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
