const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("typescript");

function loadTs(relPath) {
  const source = fs.readFileSync(require.resolve(relPath), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const mod = {};
  new Function("exports", "require", outputText)(mod, require);
  return mod;
}

const sd = loadTs("../src/utils/senseDisplay.ts");

const makeChoice = ({
  surface = "人気",
  headword = "人気",
  reading = "にんき",
  glosses = ["popularity, public favor"],
  pos = ["noun (common) (futsuumeishi)"],
  componentIndex = -1,
  entryIndex = 0,
  senseIndex = 0,
} = {}) => ({
  word: { surface, reading, lemma: headword, pos: pos[0] || "" },
  entry: { headword, reading, kanji: [headword], kana: [reading], senses: [{ glosses, pos }], id: null },
  sense: { glosses, pos },
  componentIndex,
  entryIndex,
  senseIndex,
});

// Dict source formatting removes dict: prefix and underscores.
assert.equal(sd.isCustomDictTag("dict:大辞林_第四版"), true);
assert.equal(sd.isCustomDictTag("noun"), false);
assert.equal(sd.formatDictSourceLabel("dict:大辞林_第四版"), "大辞林 第四版");
assert.equal(sd.normalizeReadingKana("ニンキ"), "にんき");

// Empty input stays safe.
assert.deepEqual(sd.groupSenseChoices([], "人気", "にんき").ordered, []);

// Separates primary senses, alternate readings, custom dict sources, and word parts.
const choices = [
  makeChoice({ reading: "にんき", glosses: ["popularity, public favor"], senseIndex: 0 }),
  makeChoice({ reading: "にんき", glosses: ["condition, tone, character"], senseIndex: 1 }),
  makeChoice({
    reading: "にんき",
    glosses: ["にんき[0]【人気】①…"],
    pos: ["dict:大辞林_第四版"],
    entryIndex: 1,
  }),
  makeChoice({ reading: "ひとけ", glosses: ["sign of life, human presence"], entryIndex: 2, senseIndex: 0 }),
  makeChoice({ reading: "ひとけ", glosses: ["humanity, humaneness"], entryIndex: 2, senseIndex: 1 }),
  // Duplicate gloss/POS under alternate reading ひとげ collapses onto ひとけ while preserving reading.
  makeChoice({ reading: "ひとげ", glosses: ["sign of life, human presence"], entryIndex: 3, senseIndex: 0 }),
  makeChoice({
    surface: "隠れる",
    headword: "隠れる",
    reading: "かくれる",
    glosses: ["to hide"],
    pos: ["Ichidan verb"],
    componentIndex: 0,
    entryIndex: 0,
  }),
];

const grouped = sd.groupSenseChoices(choices, "人気", "にんき");
assert.equal(grouped.primary.length, 2);
assert.equal(grouped.otherReadings.length, 2);
assert.equal(grouped.dictionarySources.length, 1);
assert.equal(grouped.wordParts.length, 1);
assert.equal(grouped.rawCount, 7);
assert.equal(grouped.collapsedCount, 1);

// Alternate reading duplicate preserved on collapsed row.
assert.equal(grouped.otherReadings[0].reading, "ひとけ");
assert.deepEqual(grouped.otherReadings[0].alternateReadings, ["ひとげ"]);
assert.equal(grouped.dictionarySources[0].sources[0], "大辞林 第四版");
assert.equal(grouped.dictionarySources[0].isCustomDict, true);

// Canonical index mapping preserves save targets and counter labels.
assert.equal(grouped.ordered[2].canonicalIndex, 3);
assert.equal(sd.findGroupedSenseIndex(grouped.ordered, 3), 2);
assert.equal(sd.senseGroupCounterLabel(grouped.ordered[0], grouped), "Sense 1/2");
assert.equal(sd.senseGroupCounterLabel(grouped.ordered[2], grouped), "Other 1/2");
assert.equal(sd.senseGroupCounterLabel(grouped.ordered[4], grouped), "Dict 1/1");
assert.equal(sd.senseGroupCounterLabel(grouped.ordered[5], grouped), "Part 1/1");

// Single primary sense with extra secondary entries clarifies why stepping exists.
const onePrimaryPlusParts = sd.groupSenseChoices(
  [
    makeChoice({ glosses: ["deciduous tree"] }),
    makeChoice({ surface: "落葉", headword: "落葉", reading: "らくよう", glosses: ["fallen leaves"], componentIndex: 0 }),
  ],
  "落葉樹",
  "らくようじゅ"
);
assert.equal(sd.senseGroupCounterLabel(onePrimaryPlusParts.ordered[0], onePrimaryPlusParts), "Sense 1/1 (+1)");

// Custom-dict-only words still populate primary instead of showing an empty main list.
const dictOnly = sd.groupSenseChoices(
  [makeChoice({ glosses: ["custom entry"], pos: ["dict:大辞林_第四版"] })],
  "人気",
  "にんき"
);
assert.equal(dictOnly.primary.length, 1);
assert.equal(dictOnly.dictionarySources.length, 0);

// Explicit save target mismatch detection & preview truncation.
assert.equal(sd.isSaveTargetDistinctFromSentence(choices[0], "人気", "にんき"), false);
assert.equal(sd.isSaveTargetDistinctFromSentence(choices[3], "人気", "にんき"), true);
assert.equal(sd.isSaveTargetDistinctFromSentence(choices[6], "隠れ場所", "かくればしょ"), true);
assert.equal(sd.isSaveTargetDistinctFromSentence(choices[0], "人気", "ニンキ"), false);
assert.equal(sd.truncatePreviewText("one two three four five six seven", 15), "one two three…");

// Compact POS formatting replaces verbose classifications with learner-friendly labels.
const posCases = [
  [["noun (common) (futsuumeishi)"], "", "Noun"],
  [["Godan verb with 'ku' ending"], "", "Verb"],
  [["Ichidan verb"], "", "Verb"],
  [["adverb (fukushi)"], "", "Adverb"],
  [["auxiliary verb"], "", "Aux verb"],
  [["adjective (keiyoushi)"], "", "Adjective"],
  [["adjectival nouns or quasi-adjectives (keiyodoshi)"], "", "Na-adj"],
  [["interjection (kandoushi)"], "", "Expression"],
  [["dict:大辞林_第四版"], "", "大辞林 第四版"],
  [[], "助詞,格助詞", "Particle"],
  [[], "助動詞,助動詞-タ", "Aux verb"],
  [[], "形状詞,一般", "Na-adj"],
  [[], "形容動詞", "Na-adj"],
  [[], "感動詞,一般", "Expression"],
  [[], "副詞", "Adverb"],
  [[], "動詞,非自立可能", "Verb"],
  [["unknown"], "", ""],
];
for (const [tags, fallback, expected] of posCases) {
  assert.equal(
    sd.formatCompactPos(tags, fallback),
    expected,
    `formatCompactPos(${JSON.stringify(tags)}, ${JSON.stringify(fallback)})`
  );
}

// Particle context parts distinguish duplicate occurrences with surrounding words.
const sentenceWords = [
  { word: { surface: "生徒" } },
  { word: { surface: "の" } },
  { word: { surface: "目に付き" } },
  { word: { surface: "、" } },
  { word: { surface: "緑" } },
  { word: { surface: "の" } },
  { word: { surface: "屋根" } },
];
assert.deepEqual(sd.buildParticleContextParts(sentenceWords, 1), {
  before: "生徒",
  surface: "の",
  after: "目に付き",
});
assert.deepEqual(sd.buildParticleContextParts(sentenceWords, 5), {
  before: "緑",
  surface: "の",
  after: "屋根",
});

console.log("Sense display grouping tests passed.");
