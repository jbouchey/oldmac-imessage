.pragma library

// Who to offer while a name is being typed in "new message": recent
// conversations first, then people from Contacts who have none in the list.
// Plain functions with no QML in them, so tests/test_suggest.js can run them.

function fold(text) {
  var s = String(text || "").toLowerCase()
  return (s.normalize ? s.normalize("NFD").replace(/[̀-ͯ]/g, "") : s).trim()
}

function digits(text) { return String(text || "").replace(/\D/g, "") }

// The same person whether written +1 (555) 010-0001 or 5550100001.
function handleKey(id) {
  var s = String(id || "")
  if (s.indexOf("@") >= 0) return s.toLowerCase()
  var d = digits(s)
  return d.length >= 10 ? d.slice(-10) : d
}

// 0 the name starts with what was typed, 1 a later word does (or every typed
// word starts one of the name's words), 2 it appears somewhere, -1 no match.
function rank(name, query) {
  var n = fold(name), q = fold(query)
  if (q === "" || n === "") return -1
  if (n.indexOf(q) === 0) return 0
  var words = n.split(/[\s,.\-_()]+/).filter(function(w) { return w !== "" })
  var typed = q.split(/\s+/)
  var all = typed.every(function(t) { return words.some(function(w) { return w.indexOf(t) === 0 }) })
  if (all) return 1
  return n.indexOf(q) >= 0 ? 2 : -1
}

// A typed number or address can find someone too.
function rankId(id, query) {
  var q = String(query || "").trim()
  if (q.indexOf("@") >= 0 || /^[A-Za-z0-9._%+-]+$/.test(q) && String(id).indexOf("@") >= 0 && q.length >= 3)
    return String(id).toLowerCase().indexOf(q.toLowerCase()) === 0 ? 2 : -1
  var d = digits(q)
  if (d.length < 3 || /[A-Za-z]/.test(q)) return -1
  return String(id).indexOf("@") < 0 && digits(id).indexOf(d) >= 0 ? 2 : -1
}

function suggest(query, chats, people, limit) {
  var max = limit > 0 ? limit : 6
  if (fold(query) === "") return []
  var found = [], seenKeys = {}, seenNames = {}
  var i, r

  for (i = 0; Array.isArray(chats) && i < chats.length; i++) {
    var c = chats[i]
    if (!c || typeof c.id !== "string") continue
    r = rank(c.name, query)
    if (r < 0 && !c.group) r = rankId(c.id, query)
    if (!c.group) { seenKeys[handleKey(c.id)] = true; seenNames[fold(c.name)] = true }
    if (r < 0) continue
    found.push({ id: c.id, name: String(c.name || c.id), group: c.group === true, people: c.people || 0,
                 chat: true, rank: r, order: i })
  }

  for (i = 0; Array.isArray(people) && i < people.length; i++) {
    var p = people[i]
    if (!p || typeof p.id !== "string" || typeof p.name !== "string") continue
    if (seenKeys[handleKey(p.id)] || seenNames[fold(p.name)]) continue
    r = rank(p.name, query)
    if (r < 0) r = rankId(p.id, query)
    if (r < 0) continue
    seenNames[fold(p.name)] = true
    found.push({ id: p.id, name: p.name, group: false, people: 0, chat: false, rank: r, order: 1000 + i })
  }

  // Best match first; among equals, recent conversations before contacts.
  found.sort(function(a, b) { return a.rank - b.rank || a.order - b.order })
  return found.slice(0, max)
}
