import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Suggest.js" as Suggest

// The Messages panel: a list of recent conversations, and one conversation
// with a box to reply in. BarWidget.qml owns the bar icon and hands this
// panel the button to anchor against.
//
// All data comes from `imsg --json`, run only while the panel is open.
// Message text is other people's: every Text here is PlainText.
Panel {
  id: root
  moduleName: "jbouchey.imessage"
  ipcTarget: "jbouchey.imessage"
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root
  readonly property bool demo: hostWidget ? hostWidget.demo === true : false

  // "list" or "thread"
  property string view: "list"
  property var chats: []
  property int selected: 0
  property var chat: null
  property var messages: []
  property bool loadingChats: false
  property bool loadingThread: false
  property bool sending: false
  property string errorText: ""
  property string noteText: ""
  property string wantedThread: ""
  // Typing a name or number for a conversation that isn't in the list.
  property bool composing: false
  property string pendingChat: ""
  // What's typed in the "to" box, and who it could mean. Names from Contacts
  // are loaded when composing starts and matched here, so typing is instant.
  property string query: ""
  property var people: []
  readonly property var suggestions: composing && query.trim() !== "" ? Suggest.suggest(query, chats, people, 6) : []
  property int suggested: 0
  onSuggestionsChanged: suggested = 0

  readonly property color fg: Commons.Color.popups.text
  readonly property color accent: Commons.Color.accent
  readonly property color dim: Qt.rgba(fg.r, fg.g, fg.b, 0.55)
  readonly property color faint: Qt.rgba(fg.r, fg.g, fg.b, 0.09)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property var timeLocale: Qt.locale(Commons.I18n.formatLocale)

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function imsgCommand(args) {
    var tool = Qt.resolvedUrl("imsg.py").toString().replace("file://", "")
    return ["python3", tool, "--json"].concat(root.demo ? ["--demo"] : []).concat(args)
  }

  function open() {
    root.view = "list"
    root.composing = false
    root.pendingChat = ""
    root.errorText = ""
    root.noteText = ""
    loadChats()
    root.controller.show()
    focusList()
  }

  function close() { root.controller.hide() }
  function toggle() { if (root.opened) root.close(); else root.open() }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  function refresh() {
    if (!root.opened) return
    if (root.view === "thread") loadThread()
    else loadChats()
  }

  function focusList() {
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }

  function loadChats() {
    if (chatsProc.running) return
    root.loadingChats = root.chats.length === 0
    chatsProc.running = true
  }

  function loadThread() {
    if (!root.chat || threadProc.running) return
    root.wantedThread = root.chat.id
    threadProc.command = root.imsgCommand(["read", "-n", "40", "--", root.chat.id])
    threadProc.running = true
  }

  function openChat(index) {
    if (index < 0 || index >= root.chats.length) return
    root.selected = index
    root.chat = root.chats[index]
    root.messages = []
    root.errorText = ""
    root.noteText = ""
    root.loadingThread = true
    root.view = "thread"
    loadThread()
    Qt.callLater(function() {
      var content = panel.loadedContent
      if (content) content.field.forceActiveFocus()
    })
  }

  // Open a conversation by its id, loading the list first if it isn't there yet.
  function openChatById(id) {
    if (!/^[A-Za-z0-9+_.@][A-Za-z0-9+\-_.@]{2,119}$/.test(String(id || ""))) return
    for (var i = 0; i < root.chats.length; i++)
      if (root.chats[i].id === id) { root.pendingChat = ""; root.openChat(i); return }
    root.pendingChat = id
    loadChats()
  }

  function showChat(target) {
    root.chat = target
    root.messages = []
    root.errorText = ""
    root.noteText = ""
    root.loadingThread = true
    root.composing = false
    root.view = "thread"
    loadThread()
    Qt.callLater(function() {
      var content = panel.loadedContent
      if (content) content.field.forceActiveFocus()
    })
  }

  function startComposing() {
    root.composing = true
    root.query = ""
    root.errorText = ""
    if (!peopleProc.running) peopleProc.running = true
    Qt.callLater(function() {
      var content = panel.loadedContent
      if (!content) return
      content.toField.text = ""
      content.toField.forceActiveFocus()
    })
  }

  function moveSuggestion(delta) {
    if (root.suggestions.length === 0) return
    root.suggested = Math.max(0, Math.min(root.suggestions.length - 1, root.suggested + delta))
  }

  // Enter in the "to" box: the highlighted suggestion, or else whatever was typed.
  function acceptRecipient() {
    if (root.suggestions.length > 0) pickSuggestion(Math.min(root.suggested, root.suggestions.length - 1))
    else resolveRecipient()
  }

  function pickSuggestion(index) {
    var s = root.suggestions[index]
    if (!s || resolveProc.running) return
    root.errorText = ""
    if (s.chat) {
      for (var i = 0; i < root.chats.length; i++)
        if (root.chats[i].id === s.id) { root.composing = false; root.openChat(i); return }
    }
    // Someone from Contacts: the tool finds an older conversation, or starts one.
    resolveProc.command = root.imsgCommand(["resolve", "--", s.id])
    resolveProc.running = true
  }

  function cleanPeople(raw) {
    var out = []
    if (!Array.isArray(raw)) return out
    for (var i = 0; i < raw.length && out.length < 5000; i++) {
      var p = raw[i]
      if (!p || typeof p.id !== "string" || typeof p.name !== "string") continue
      if (!/^(\+?[0-9]{3,15}|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]{1,80})$/.test(p.id) || p.id.length > 120) continue
      var name = p.name.replace(/\s+/g, " ").trim().slice(0, 80)
      if (name !== "") out.push({ id: p.id, name: name })
    }
    return out
  }

  function cancelComposing() {
    root.composing = false
    root.errorText = ""
    focusList()
  }

  function resolveRecipient() {
    var content = panel.loadedContent
    if (!content || resolveProc.running) return
    var who = String(content.toField.text || "").trim()
    if (who === "") return
    root.errorText = ""
    resolveProc.command = root.imsgCommand(["resolve", "--", who])
    resolveProc.running = true
  }

  function backToList() {
    root.view = "list"
    root.composing = false
    root.errorText = ""
    root.noteText = ""
    loadChats()
    focusList()
  }

  function move(delta) {
    if (root.chats.length === 0) return
    root.selected = Math.max(0, Math.min(root.chats.length - 1, root.selected + delta))
  }

  function sendCurrent() {
    var content = panel.loadedContent
    if (!content || !root.chat || root.sending || sendProc.running) return
    var text = String(content.field.text || "")
    if (text.trim() === "") return
    root.sending = true
    root.errorText = ""
    root.noteText = ""
    // The text goes in through a pipe, so it never shows in a process list.
    sendProc.outgoing = text.slice(0, 4000)
    sendProc.command = root.imsgCommand(["send", "--yes", "--stdin", "--", root.chat.id])
    sendProc.stdinEnabled = true
    sendProc.running = true
  }

  // Bounded and shape-checked before anything is shown.
  function cleanChats(raw) {
    var out = []
    if (!Array.isArray(raw)) return out
    for (var i = 0; i < raw.length && out.length < 60; i++) {
      var c = raw[i]
      if (!c || typeof c.id !== "string" || c.id.length > 120) continue
      out.push({
        id: c.id, name: String(c.name || c.id).slice(0, 80), group: c.group === true,
        service: String(c.service || ""), people: Array.isArray(c.people) ? c.people.length : 0,
        time: Number(c.time) || 0, fromMe: c.from_me === true, text: String(c.text || "").slice(0, 200)
      })
    }
    return out
  }

  function cleanMessages(raw) {
    var out = []
    if (!Array.isArray(raw)) return out
    var previous = 0
    for (var i = Math.max(0, raw.length - 80); i < raw.length; i++) {
      var m = raw[i]
      if (!m) continue
      var time = Number(m.time) || 0
      var files = Array.isArray(m.attachments) ? m.attachments.length : 0
      var text = String(m.text || "").slice(0, 4000)
      if (text === "" && files === 0) continue
      out.push({
        fromMe: m.from_me === true, text: text, sender: String(m.sender || "").slice(0, 60), files: files,
        time: time, showTime: time - previous > 900, reaction: m.reaction === true,
        failed: Number(m.error) > 0
      })
      previous = time
    }
    return out
  }

  function timeLabel(seconds) {
    if (!seconds) return ""
    var date = new Date(seconds * 1000), now = new Date()
    if (date.toDateString() === now.toDateString()) return date.toLocaleTimeString(root.timeLocale, Locale.ShortFormat)
    if (now.getTime() - date.getTime() < 6 * 86400000)
      return date.toLocaleString(root.timeLocale, "ddd ") + date.toLocaleTimeString(root.timeLocale, Locale.ShortFormat)
    return date.toLocaleDateString(root.timeLocale, date.getFullYear() === now.getFullYear() ? "MMM d" : "MMM d, yyyy")
  }

  function parse(text) {
    try { return JSON.parse(text || "null") } catch (e) { return null }
  }

  Process {
    id: chatsProc
    command: root.imsgCommand(["chats", "-n", "30"])
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.loadingChats = false
        var res = root.parse(text)
        if (Array.isArray(res)) {
          var keep = root.chats.length > 0 && root.selected < root.chats.length ? root.chats[root.selected].id : ""
          root.chats = root.cleanChats(res)
          for (var i = 0; keep !== "" && i < root.chats.length; i++)
            if (root.chats[i].id === keep) { root.selected = i; break }
          if (root.selected >= root.chats.length) root.selected = 0
          if (root.view === "list" && !root.composing) root.errorText = ""
          if (root.pendingChat !== "") {
            var wanted = root.pendingChat
            root.pendingChat = ""
            for (var j = 0; j < root.chats.length; j++)
              if (root.chats[j].id === wanted) { root.openChat(j); break }
          }
        } else if (root.view === "list") {
          root.errorText = res && res.error ? String(res.error).slice(0, 200) : strings.t("error.generic")
        }
      }
    }
  }

  Process {
    id: threadProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.loadingThread = false
        var res = root.parse(text)
        if (!root.chat || root.wantedThread !== root.chat.id) { if (root.view === "thread") root.loadThread(); return }
        if (res && Array.isArray(res.messages)) {
          var before = root.messages.length
          root.messages = root.cleanMessages(res.messages)
          var content = panel.loadedContent
          if (content && (before === 0 || content.thread.atYEnd)) Qt.callLater(content.thread.positionViewAtEnd)
        } else if (root.view === "thread") {
          root.errorText = res && res.error ? String(res.error).slice(0, 200) : strings.t("error.generic")
        }
      }
    }
  }

  Process {
    id: resolveProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var res = root.parse(text)
        var found = res && typeof res.id === "string" ? root.cleanChats([res]) : []
        if (found.length === 1) root.showChat(found[0])
        else root.errorText = res && typeof res.error === "string" ? res.error.slice(0, 200) : strings.t("error.generic")
      }
    }
  }

  // A miss here only means no suggestions: typing a full name or number still works.
  Process {
    id: peopleProc
    command: root.imsgCommand(["people"])
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var res = root.parse(text)
        if (Array.isArray(res)) root.people = root.cleanPeople(res)
      }
    }
  }

  Process {
    id: sendProc
    property string outgoing: ""
    onStarted: {
      if (!stdinEnabled) return
      write(outgoing)
      outgoing = ""
      stdinEnabled = false
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.sending = false
        var res = root.parse(text)
        var content = panel.loadedContent
        if (res && res.sent === true && !(Number(res.error) > 0)) {
          if (content) content.field.text = ""
          root.noteText = strings.t(res.delivered === true ? "send.delivered"
            : res.service && res.service !== "iMessage" ? "send.sentText" : "send.sent")
          root.messages = []
          root.loadThread()
        } else {
          root.errorText = res && typeof res.error === "string" ? res.error.slice(0, 200)
            : res && typeof res.why === "string" && res.why !== "" ? res.why.slice(0, 200) : strings.t("send.failed")
        }
        if (content && root.view === "thread") content.field.forceActiveFocus()
      }
    }
  }

  // New messages show up without a key press, but only while the panel is open.
  Timer {
    interval: root.view === "thread" ? 8000 : 20000
    running: root.opened && !root.sending && !root.demo
    repeat: true
    onTriggered: root.refresh()
  }

  component Plain: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: root.fontFamily
    font.pixelSize: Style.font.body
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    centerOnBar: false
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keys
      property alias field: field
      property alias thread: thread
      property alias toField: toField
      implicitHeight: Style.space(560)
      anchors.fill: parent
      // In a conversation the reply box has the keyboard.
      blocked: root.view === "thread" || root.composing
      onMoveRequested: function(dx, dy) { if (dy !== 0) root.move(dy) }
      onActivateRequested: root.openChat(root.selected)
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "r" || t === "R") root.loadChats()
        else if (t === "n" || t === "N") root.startComposing()
      }

      // ---- Header
      Item {
        id: header
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        height: Style.space(34)

        Plain {
          id: backGlyph
          visible: root.view === "thread"
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          text: Commons.I18n.rightToLeft ? "\u{F0054}" : "\u{F004D}"
          color: root.dim
          font.pixelSize: Style.font.subtitle

          MouseArea {
            anchors.fill: parent
            anchors.margins: -Style.space(6)
            cursorShape: Qt.PointingHandCursor
            onClicked: root.backToList()
          }
        }

        Plain {
          anchors.left: backGlyph.visible ? backGlyph.right : parent.left
          anchors.leftMargin: backGlyph.visible ? Style.space(10) : 0
          anchors.right: headerNote.left
          anchors.rightMargin: Style.space(10)
          anchors.verticalCenter: parent.verticalCenter
          text: root.view === "thread" && root.chat ? root.chat.name : strings.t("title")
          font.pixelSize: Style.font.subtitle
          font.bold: true
          elide: Text.ElideRight
        }

        // Start a conversation with someone who isn't in the list (same as N).
        Plain {
          id: newGlyph
          visible: root.view === "list"
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: "\u{F090C}"
          color: newArea.containsMouse || root.composing ? root.accent : root.dim
          font.pixelSize: Style.font.subtitle

          MouseArea {
            id: newArea
            anchors.fill: parent
            anchors.margins: -Style.space(6)
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: { if (root.composing) root.cancelComposing(); else root.startComposing() }
          }
        }

        Plain {
          id: headerNote
          anchors.right: newGlyph.visible ? newGlyph.left : parent.right
          anchors.rightMargin: newGlyph.visible ? Style.space(10) : 0
          anchors.verticalCenter: parent.verticalCenter
          color: root.dim
          font.pixelSize: Style.font.bodySmall
          text: root.view === "thread" && root.chat
            ? (root.chat.group ? strings.tn("group.people", root.chat.people).arg(Commons.I18n.formatNumber(root.chat.people))
                               : root.chat.service)
            : ""
        }
      }

      // ---- Who a new conversation is with
      TextField {
        id: toField
        visible: root.view === "list" && root.composing
        anchors.top: header.bottom
        anchors.topMargin: Style.space(6)
        anchors.left: parent.left
        anchors.right: parent.right
        foreground: root.fg
        font.family: root.fontFamily
        maximumLength: 120
        placeholderText: strings.t("placeholder.to")
        onTextChanged: { root.query = text; if (root.errorText !== "") root.errorText = "" }

        Keys.onPressed: function(event) {
          if (event.key === Qt.Key_Escape) {
            root.cancelComposing(); event.accepted = true
          } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            root.acceptRecipient(); event.accepted = true
          } else if (event.key === Qt.Key_Down || event.key === Qt.Key_Up) {
            root.moveSuggestion(event.key === Qt.Key_Down ? 1 : -1); event.accepted = true
          }
        }
      }

      // ---- Who that could be: recent conversations, then Contacts
      ListView {
        id: suggestList
        visible: root.view === "list" && root.composing && root.query.trim() !== ""
        anchors.top: toField.bottom
        anchors.topMargin: Style.space(6)
        anchors.bottom: footer.top
        anchors.bottomMargin: Style.space(6)
        anchors.left: parent.left
        anchors.right: parent.right
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        model: root.suggestions
        currentIndex: root.suggested
        highlightMoveDuration: 0

        delegate: Item {
          id: hit
          required property var modelData
          required property int index
          width: suggestList.width
          height: Style.space(38)

          Rectangle {
            anchors.fill: parent
            radius: Style.cornerRadius
            color: hit.index === root.suggested ? root.faint : "transparent"
          }

          Plain {
            id: hitName
            anchors.left: parent.left
            anchors.leftMargin: Style.space(10)
            anchors.right: hitDetail.left
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            text: hit.modelData.name
            font.bold: true
            elide: Text.ElideRight
          }

          Plain {
            id: hitDetail
            anchors.right: parent.right
            anchors.rightMargin: Style.space(10)
            anchors.verticalCenter: parent.verticalCenter
            text: hit.modelData.group
              ? strings.tn("group.people", hit.modelData.people).arg(Commons.I18n.formatNumber(hit.modelData.people))
              : hit.modelData.id
            color: root.dim
            font.pixelSize: Style.font.bodySmall
          }

          MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: root.suggested = hit.index
            onClicked: root.pickSuggestion(hit.index)
          }
        }
      }

      Plain {
        visible: suggestList.visible && root.suggestions.length === 0 && root.errorText === ""
        anchors.top: suggestList.top
        anchors.topMargin: Style.space(10)
        anchors.left: parent.left
        anchors.leftMargin: Style.space(10)
        anchors.right: parent.right
        wrapMode: Text.Wrap
        color: root.dim
        text: strings.t("suggest.none")
      }

      // ---- Conversations
      ListView {
        id: list
        visible: root.view === "list" && !suggestList.visible
        anchors.top: toField.visible ? toField.bottom : header.bottom
        anchors.topMargin: Style.space(6)
        anchors.bottom: footer.top
        anchors.bottomMargin: Style.space(6)
        anchors.left: parent.left
        anchors.right: parent.right
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        model: root.chats
        currentIndex: root.selected
        highlightMoveDuration: 0
        onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)

        delegate: Item {
          id: row
          required property var modelData
          required property int index
          width: list.width
          height: Style.space(54)

          Rectangle {
            anchors.fill: parent
            radius: Style.cornerRadius
            color: row.index === root.selected ? root.faint : "transparent"
          }

          Plain {
            id: rowName
            anchors.left: parent.left
            anchors.leftMargin: Style.space(10)
            anchors.right: rowTime.left
            anchors.rightMargin: Style.space(8)
            anchors.top: parent.top
            anchors.topMargin: Style.space(8)
            text: row.modelData.name
            font.bold: true
            elide: Text.ElideRight
          }

          Plain {
            id: rowTime
            anchors.right: parent.right
            anchors.rightMargin: Style.space(10)
            anchors.baseline: rowName.baseline
            text: root.timeLabel(row.modelData.time)
            color: root.dim
            font.pixelSize: Style.font.bodySmall
          }

          Plain {
            anchors.left: rowName.left
            anchors.right: parent.right
            anchors.rightMargin: Style.space(10)
            anchors.top: rowName.bottom
            anchors.topMargin: Style.space(3)
            text: row.modelData.fromMe ? strings.t("you.prefix").arg(row.modelData.text) : row.modelData.text
            color: root.dim
            font.pixelSize: Style.font.bodySmall
            elide: Text.ElideRight
            maximumLineCount: 1
          }

          MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.openChat(row.index)
          }
        }
      }

      // ---- One conversation
      ListView {
        id: thread
        visible: root.view === "thread"
        anchors.top: header.bottom
        anchors.topMargin: Style.space(6)
        anchors.bottom: field.top
        anchors.bottomMargin: Style.space(8)
        anchors.left: parent.left
        anchors.right: parent.right
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        spacing: Style.space(4)
        model: root.messages

        delegate: Column {
          id: line
          required property var modelData
          width: thread.width
          spacing: Style.space(2)

          Plain {
            visible: line.modelData.showTime
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            topPadding: Style.space(6)
            text: root.timeLabel(line.modelData.time)
            color: root.dim
            font.pixelSize: Style.font.bodySmall
          }

          Plain {
            visible: !line.modelData.fromMe && root.chat !== null && root.chat.group
            leftPadding: Style.space(10)
            text: line.modelData.sender
            color: root.dim
            font.pixelSize: Style.font.bodySmall
          }

          Rectangle {
            id: bubble
            readonly property real limit: Math.round(line.width * 0.78)
            anchors.right: line.modelData.fromMe ? parent.right : undefined
            anchors.left: line.modelData.fromMe ? undefined : parent.left
            width: Math.min(limit, bubbleText.implicitWidth)
            height: bubbleText.height
            radius: Style.cornerRadius
            color: line.modelData.failed ? Qt.rgba(Commons.Color.urgent.r, Commons.Color.urgent.g, Commons.Color.urgent.b, 0.30)
              : line.modelData.fromMe ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.28) : root.faint

            Plain {
              id: bubbleText
              width: bubble.width
              padding: Style.space(8)
              leftPadding: Style.space(10)
              rightPadding: Style.space(10)
              wrapMode: Text.Wrap
              text: (line.modelData.text
                + (line.modelData.files > 0 ? (line.modelData.text ? "\n" : "") + "\u{F0066} " + strings.t("attachment") : ""))
              color: line.modelData.reaction ? root.dim : root.fg
              font.italic: line.modelData.reaction
            }
          }
        }
      }

      Plain {
        visible: (list.visible && root.chats.length === 0) || (root.view === "thread" && root.messages.length === 0)
        anchors.centerIn: root.view === "list" ? list : thread
        color: root.dim
        text: (root.view === "list" ? root.loadingChats : root.loadingThread) ? strings.t("loading")
          : root.errorText !== "" ? "" : strings.t(root.view === "list" ? "empty.chats" : "empty.thread")
      }

      // ---- Reply box
      TextField {
        id: field
        visible: root.view === "thread"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: footer.top
        anchors.bottomMargin: Style.space(6)
        foreground: root.fg
        font.family: root.fontFamily
        enabled: !root.sending
        maximumLength: 2000
        placeholderText: root.chat
          ? strings.t(root.chat.service === "SMS" && !root.chat.group ? "placeholder.sms" : "placeholder").arg(root.chat.name)
          : ""

        Keys.onPressed: function(event) {
          if (event.key === Qt.Key_Escape) {
            root.backToList(); event.accepted = true
          } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            root.sendCurrent(); event.accepted = true
          } else if (event.key === Qt.Key_PageUp) {
            thread.contentY = Math.max(thread.originY, thread.contentY - thread.height * 0.8); event.accepted = true
          } else if (event.key === Qt.Key_PageDown) {
            thread.contentY = Math.max(thread.originY,
              Math.min(thread.originY + thread.contentHeight - thread.height, thread.contentY + thread.height * 0.8))
            event.accepted = true
          }
        }
      }

      // ---- Footer: what went wrong, what just happened, or which keys work
      Plain {
        id: footer
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: Style.space(20)
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        font.pixelSize: Style.font.bodySmall
        color: root.errorText !== "" ? Commons.Color.urgent : root.dim
        text: root.errorText !== "" ? root.errorText
          : root.sending ? strings.t("sending")
          : root.noteText !== "" ? root.noteText
          : strings.t(root.view === "thread" ? "hint.thread" : root.composing ? "hint.to" : "hint.list")
      }
    }
  }
}
