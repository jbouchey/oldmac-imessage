import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// iMessage through a Mac you own: a bar icon that hosts the panel in
// Panel.qml. Everything goes through imsg.py beside this file, which reaches
// the Mac over SSH; this plugin stores nothing itself.
//
// Once a minute it asks imsg for unread messages that arrived since the last
// one seen, raises a notification for each, and marks the icon until the
// panel is opened. Settings, with `omarchy bar set jbouchey.imessage`:
//   checkMinutes  how often to check; 0 turns checking off (default 1)
//   showText      false keeps message text out of notifications (default true)
BarWidget {
  id: root
  moduleName: "jbouchey.imessage"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // Made-up conversations and no connection, for looking at the plugin.
  property bool demo: false
  property int unread: 0
  property bool offline: false
  readonly property string imsg: Qt.resolvedUrl("imsg.py").toString().replace("file://", "")
  readonly property bool showText: setting("showText", true) !== false
  readonly property int checkMinutes: Math.max(0, Math.min(60, Number(setting("checkMinutes", 1)) || 0))

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function imsgCommand(args) {
    return ["python3", root.imsg, "--json"].concat(root.demo ? ["--demo"] : []).concat(args)
  }

  // Text from a message is somebody else's: no markup, bounded, and never
  // able to read as an option to the notification command.
  function plain(text, max) {
    var t = String(text || "").replace(/[<>]/g, function(c) { return c === "<" ? "‹" : "›" })
      .replace(/\s+/g, " ").trim().slice(0, max)
    return t.charAt(0) === "-" ? "⁠" + t : t
  }

  function handlePoll(text) {
    var res = null
    try { res = JSON.parse(text || "null") } catch (e) {}
    if (!res || res.error !== undefined || !Array.isArray(res["new"])) { root.offline = true; return }
    root.offline = false
    var fresh = res["new"].slice(-20)
    if (fresh.length === 0) return
    if (!root.opened) root.unread += fresh.length
    if (panelLoader.item && root.opened) panelLoader.item.refresh()
    var shown = fresh.slice(-3)
    for (var i = 0; i < shown.length; i++) {
      var m = shown[i]
      var who = m.group && m.sender ? strings.t("notify.group").arg(plain(m.sender, 40)).arg(plain(m.name, 40)) : plain(m.name, 60)
      Quickshell.execDetached(["omarchy-notification-send", "--app-name", "Messages", "-g", "\u{F0369}",
        who || "Messages", root.showText ? (plain(m.text, 200) || strings.t("attachment")) : strings.t("notify.hidden"),
        "--exec", "omarchy-shell", "jbouchey.imessage"].concat(
          /^[A-Za-z0-9+_.@][A-Za-z0-9+\-_.@]{2,119}$/.test(String(m.id || "")) ? ["openChat", m.id] : ["open"]))
    }
  }

  Timer {
    interval: root.checkMinutes * 60000
    running: root.checkMinutes > 0 && !root.demo
    repeat: true
    triggeredOnStart: true
    onTriggered: if (!pollProc.running) pollProc.running = true
  }

  Process {
    id: pollProc
    command: root.imsgCommand(["poll"])
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.handlePoll(text)
    }
  }

  // ---- Panel hosting, the same contract the clock uses: the bar finds
  //      open/close/opened on this widget.
  readonly property bool opened: panelLoader.item ? panelLoader.item.opened === true : false
  onOpenedChanged: if (opened) unread = 0

  function open() { if (panelLoader.item) panelLoader.item.open() }
  function close() { if (panelLoader.item) panelLoader.item.close() }
  function togglePanel() { if (panelLoader.item) panelLoader.item.toggle() }

  readonly property bool popoutSwitchClosing: panelLoader.item ? panelLoader.item.popoutSwitchClosing === true : false
  function closeForPopoutSwitch() { if (panelLoader.item) panelLoader.item.closeForPopoutSwitch() }

  function injectPanel() {
    var target = panelLoader.item
    if (!target) return
    target.bar = root.bar
    target.settings = root.settings
    target.anchorItem = button
    target.hostWidget = root
  }

  onBarChanged: injectPanel()
  onSettingsChanged: injectPanel()

  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }

  // omarchy-shell jbouchey.imessage toggle
  ShellIpc {
    target: "jbouchey.imessage"
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.togglePanel() }
    // What a click on a notification runs: the panel, on that conversation.
    function openChat(chatId: string): void {
      root.open()
      if (panelLoader.item) panelLoader.item.openChatById(chatId)
    }
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.unread > 0 ? "\u{F1941}" : "\u{F0369}"
    active: root.unread > 0
    dimmed: root.offline
    tooltipText: root.offline ? strings.t("tooltip.offline")
      : root.unread > 0 ? strings.tn("tooltip.new", root.unread).arg(Commons.I18n.formatNumber(root.unread))
      : strings.t("tooltip.none")
    onPressed: function(mouseButton) { root.togglePanel() }
  }
}
