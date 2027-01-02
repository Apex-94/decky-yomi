// Unit tests for pure Japanese display helpers in src/utils/japaneseDisplay.ts.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

function loadTs(relPath, mocks = {}) {
  const source = fs.readFileSync(require.resolve(relPath), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    require: (id) => {
      if (id in mocks) return mocks[id];
      throw new Error(`Unexpected import: ${id}`);
    },
  });
  return exports;
}

const readings = loadTs("../src/utils/readings.ts");
const jp = loadTs("../src/utils/japaneseDisplay.ts", { "./readings": readings });
const plain = (value) => JSON.parse(JSON.stringify(value));

// 1. Hiragana normalization
assert.equal(jp.toHiragana("ウインドベル"), "ういんどべる");
assert.equal(jp.toHiragana("キギ"), "きぎ");
assert.equal(jp.toHiragana("そよ風"), "そよ風");

// 2. Okurigana-trimmed ruby segments (no kana-on-kana clutter, keep 々 attached)
assert.deepEqual(plain(jp.rubySegments("そよ風", "そよかぜ")), [{ text: "そよ" }, { text: "風", rt: "かぜ" }]);
assert.deepEqual(plain(jp.rubySegments("吹き", "ふき")), [{ text: "吹", rt: "ふ" }, { text: "き" }]);
assert.deepEqual(plain(jp.rubySegments("落ちた", "おちた")), [{ text: "落", rt: "お" }, { text: "ちた" }]);
assert.deepEqual(plain(jp.rubySegments("木々", "きぎ")), [{ text: "木々", rt: "きぎ" }]);
assert.deepEqual(plain(jp.rubySegments("ざわつく", "ざわつく")), [{ text: "ざわつく" }]);
assert.deepEqual(plain(jp.rubySegments("ベル", "べる")), [{ text: "ベル" }]);

// 3. Deduplicated headword display (alternate dictionary readings win for same spelling)
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "木々", reading: "キギ", base: "木々", pos: "noun" }, "木々", "きぎ")),
  { surface: "木々", primaryReading: "きぎ", showArrow: false, headword: "木々", arrowReading: "" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "生物", reading: "セイブツ", base: "生物", pos: "noun" }, "生物", "なまもの")),
  { surface: "生物", primaryReading: "なまもの", showArrow: false, headword: "生物", arrowReading: "" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "生物", reading: "セイブツ", base: "生物", pos: "noun" }, "生物", "せいぶつ")),
  { surface: "生物", primaryReading: "せいぶつ", showArrow: false, headword: "生物", arrowReading: "" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "生物", reading: "セイブツ", base: "生物", pos: "noun" })),
  { surface: "生物", primaryReading: "せいぶつ", showArrow: false, headword: "生物", arrowReading: "" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "落ちた", reading: "オチタ", base: "落ちる", pos: "verb" }, "落ちる", "おちる")),
  { surface: "落ちた", primaryReading: "おちた", showArrow: true, headword: "落ちる", arrowReading: "おちる" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "だんご", reading: "ダンゴ", base: "だんご", pos: "noun" }, "団子", "だんご")),
  { surface: "だんご", primaryReading: "", showArrow: true, headword: "団子", arrowReading: "" }
);
assert.deepEqual(
  plain(jp.formatHeadwordDisplay({ surface: "ベル", reading: "ベル", base: "ベル", pos: "noun" }, "ベル", "べる")),
  { surface: "ベル", primaryReading: "", showArrow: false, headword: "ベル", arrowReading: "" }
);

// 4. Compact POS labels + custom dictionary attribution (dict:*) preserved separately
assert.equal(jp.compactPos(["noun (common) (futsuumeishi)"]), "noun");
assert.equal(jp.compactPos(["Godan verb with 'ku' ending", "intransitive verb"]), "verb · intrans.");
assert.equal(jp.compactPos(["adjectival nouns or quasi-adjectives (keiyodoshi)"]), "な-adj.");
assert.equal(jp.compactPos("名詞, 固有名詞, 人名"), "name");
assert.equal(jp.compactPos("unknown"), "");
assert.deepEqual(
  plain(jp.splitPosAndSources(["dict:pixiv_full", "dict:other_dict", "noun (common) (futsuumeishi)"])),
  { pos: "noun", sources: ["pixiv_full", "other_dict"] }
);
assert.deepEqual(
  plain(jp.splitPosAndSources(["dict:pixiv_full"])),
  { pos: "", sources: ["pixiv_full"] }
);
assert.deepEqual(
  plain(jp.splitPosAndSources(["dict:other_dict", "noun", "dict:pixiv_full", "dict:other_dict"])),
  { pos: "noun", sources: ["other_dict", "pixiv_full"] }
);

// 4b. Pure sense grouping preserves distinct readings & dictionary sources
const seibutsuWord = { word: { surface: "生物", reading: "セイブツ", base: "生物", pos: "noun" } };
const seibutsuChoices = [
  {
    word: seibutsuWord.word,
    entry: { headword: "生物", reading: "せいぶつ", kanji: ["生物"], kana: ["せいぶつ"], senses: [] },
    sense: { glosses: ["living thing"], pos: ["noun (common) (futsuumeishi)"] },
    senseIndex: 0,
    entryIndex: 0,
    componentIndex: -1,
  },
  {
    word: seibutsuWord.word,
    entry: { headword: "生物", reading: "なまもの", kanji: ["生物"], kana: ["なまもの"], senses: [] },
    sense: { glosses: ["raw food"], pos: ["dict:pixiv_full", "noun"] },
    senseIndex: 0,
    entryIndex: 1,
    componentIndex: -1,
  },
];
const grouped = plain(jp.groupSensesByEntry(seibutsuChoices, seibutsuWord));
assert.equal(grouped.length, 2);
assert.equal(grouped[0].headword, "生物");
assert.equal(grouped[0].reading, "せいぶつ");
assert.equal(grouped[0].showReading, false);
assert.deepEqual(grouped[0].sources, []);
assert.equal(grouped[1].headword, "生物");
assert.equal(grouped[1].reading, "なまもの");
assert.equal(grouped[1].showReading, true);
assert.equal(grouped[1].dominantPos, "noun");
assert.deepEqual(grouped[1].sources, ["pixiv_full"]);

// A compound row labels its own reading, so each component needs a separate label.
const component = { ...seibutsuChoices[1], componentIndex: 0 };
assert.equal(jp.formatSenseLabel(component, "せいぶつがく", true), "生物(なまもの)");
assert.equal(jp.formatSenseLabel(component, "", false), "生物");
assert.equal(jp.formatSenseLabel(seibutsuChoices[0], "せいぶつ", true), "");
assert.equal(jp.formatSenseLabel(seibutsuChoices[1], "せいぶつ", true), "生物(なまもの)");
assert.equal(jp.formatSenseLabel(seibutsuChoices[1], "", false), "");
const inflected = {
  componentIndex: 0,
  word: { surface: "落ちた", reading: "オチタ" },
  entry: { headword: "落ちる", reading: "おちる" },
};
assert.equal(jp.formatSenseLabel(inflected, "", true), "落ちた(おちた) → 落ちる(おちる)");
assert.equal(jp.formatSenseLabel(inflected, "", false), "落ちた → 落ちる");
assert.equal(jp.formatSenseLabel({ ...inflected, componentIndex: -1 }, "おちた", true), "→ 落ちる(おちる)");

// 4c. Interactive token contract + particle context snippet
assert.equal(jp.isInteractiveToken({ word: { surface: "を" }, skipped: true, grammar: { summary: "を — particle", notes: [] } }), true);
assert.equal(jp.isInteractiveToken({ word: { surface: "。" }, skipped: true }), false);
assert.equal(jp.isInteractiveToken({ word: { surface: "生物" }, skipped: false }), true);
assert.deepEqual(
  plain(jp.getParticleContext(
    [{ word: { surface: "生物" } }, { word: { surface: "を" }, skipped: true, grammar: { summary: "を — particle", notes: [] } }, { word: { surface: "学ぶ" } }],
    1
  )),
  { prev: "生物", surface: "を", next: "学ぶ", leadingEllipsis: false, trailingEllipsis: false }
);

// 5. Kinsoku punctuation gluing & gapless katakana compound joining
const raw = "「ウインドベル」が吹く。";
const words = [
  { word: { surface: "「", start: 0, end: 1, reading: "", base: "「", pos: "" }, skipped: true },
  { word: { surface: "ウインド", start: 1, end: 5, reading: "ウインド", base: "ウインド", pos: "名詞" } },
  { word: { surface: "ベル", start: 5, end: 7, reading: "ベル", base: "ベル", pos: "名詞" } },
  { word: { surface: "」", start: 7, end: 8, reading: "", base: "」", pos: "" }, skipped: true },
  { word: { surface: "が", start: 8, end: 9, reading: "ガ", base: "が", pos: "助詞" }, skipped: true, grammar: { summary: "が — particle", notes: [] } },
  { word: { surface: "吹く", start: 9, end: 11, reading: "フク", base: "吹く", pos: "動詞" } },
  { word: { surface: "。", start: 11, end: 12, reading: "", base: "。", pos: "" }, skipped: true },
];
const { groups, trailingText } = jp.groupSentenceTokens(raw, words);
assert.equal(trailingText, "");
assert.equal(groups.length, 3);
assert.deepEqual(plain(groups[0].items.map((x) => x.wordResult.word.surface)), ["「", "ウインド", "ベル", "」"]);
assert.equal(groups[0].nowrap, true);
assert.equal(groups[0].items[1].joinNext, true);
assert.equal(groups[0].items[2].joinPrev, true);
assert.deepEqual(plain(groups[1].items.map((x) => x.wordResult.word.surface)), ["が"]);
assert.deepEqual(plain(groups[2].items.map((x) => x.wordResult.word.surface)), ["吹く", "。"]);
assert.equal(groups[2].nowrap, true);

console.log("Japanese display helper tests passed.");
