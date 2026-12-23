// node tests/test_suggest.js
const fs = require("fs"), path = require("path"), assert = require("assert")
const source = fs.readFileSync(path.join(__dirname, "..", "Suggest.js"), "utf8").replace(/^\.pragma library$/m, "")
const S = new Function(source + "; return { suggest, rank, rankId, handleKey, fold }")()

const chats = [
  { id: "+15550100002", name: "Blake Sample", group: false },
  { id: "chat123456", name: "Trail crew", group: true, people: 3 },
  { id: "+15550100001", name: "Avery Example", group: false },
]
const people = [
  { id: "+15550100001", name: "Avery Example" },
  { id: "+15550100007", name: "Avery Zed" },
  { id: "casey@example.com", name: "Casey Placeholder" },
  { id: "+15550100004", name: "Devon Standin" },
  { id: "+15550100008", name: "Zoë Avery-Sample" },
  { id: "+15550100009", name: "<img src=x> Markup" },
]
const names = (q, limit) => S.suggest(q, chats, people, limit).map(s => s.name)
let ran = 0
const test = (what, fn) => { fn(); ran++ }

test("nothing typed, nothing offered", () => {
  assert.deepStrictEqual(names(""), [])
  assert.deepStrictEqual(names("   "), [])
})
test("the start of a first name finds everyone with it, conversations first", () => {
  assert.deepStrictEqual(names("av"), ["Avery Example", "Avery Zed", "Zoë Avery-Sample"])
  assert.strictEqual(S.suggest("av", chats, people)[0].chat, true)
})
test("someone already in the list is offered once", () => {
  assert.strictEqual(names("avery example").length, 1)
})
test("a last name, any case, with or without accents", () => {
  assert.deepStrictEqual(names("STANDIN"), ["Devon Standin"])
  assert.deepStrictEqual(names("zoe"), ["Zoë Avery-Sample"])
})
test("first and last name both part typed", () => {
  assert.deepStrictEqual(names("dev st"), ["Devon Standin"])
  assert.deepStrictEqual(names("dev zz"), [])
})
test("the middle of a word ranks last", () => {
  assert.deepStrictEqual(names("ample"), ["Blake Sample", "Avery Example", "Zoë Avery-Sample"])
})
test("group conversations are offered by name", () => {
  const hit = S.suggest("trail", chats, people)[0]
  assert.deepStrictEqual([hit.name, hit.group, hit.people], ["Trail crew", true, 3])
})
test("part of a number or the start of an address", () => {
  assert.deepStrictEqual(names("010-0004"), ["Devon Standin"])
  assert.deepStrictEqual(names("casey@"), ["Casey Placeholder"])
  assert.deepStrictEqual(names("12"), [])
})
test("no more than asked for", () => {
  assert.strictEqual(names("a", 2).length, 2)
  assert.ok(S.suggest("e", chats, people).length <= 6)
})
test("a contact whose number already has a conversation is that conversation", () => {
  const out = S.suggest("555", [{ id: "+15550100004", name: "D", group: false }], people)
  assert.ok(!out.some(s => s.name === "Devon Standin"))
})
test("odd input is passed over, markup-shaped names stay as text", () => {
  assert.deepStrictEqual(S.suggest("x", null, [null, { id: 5 }, { name: "x" }]), [])
  assert.deepStrictEqual(names("<img"), ["<img src=x> Markup"])
  assert.deepStrictEqual(names("(.*"), [])
})
console.log(`ok, ${ran} tests`)
