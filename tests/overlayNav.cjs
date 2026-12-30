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

const nav = loadTs("../src/utils/overlayNav.ts");

const makeWord = (surface, hasLookup, skipped = false) => ({
  word: { surface, reading: "", lemma: surface, pos: "noun" },
  lookup: hasLookup ? { query: surface, entries: [{ kanji: [surface], kana: [], senses: [{ glosses: ["g"], pos: [] }], id: 1 }], kanji: [] } : null,
  skipped,
});

const words = [
  makeWord("は", false, true),
  makeWord("学校", true, false),
  makeWord("に", false, true),
  makeWord("未知", false, false),
  makeWord("行った", true, false),
];
const result = { raw_text: "学校に行った", words, image_path: "", timestamp: "t1" };

// Session creation selects first defined non-skipped word.
let session = nav.createCaptureSession(7, "3068300", result);
assert.equal(session.id, 7);
assert.equal(session.resultRev, 0);
assert.equal(session.appId, "3068300");
assert.equal(session.wordIdx, 1);
assert.equal(session.detailsTab, "senses");

// First defined fallback when no word has lookup entries.
assert.equal(nav.firstDefinedWordIndex([makeWord("は", false, true)]), 0);

// Per-word sense selection, saved keys, explanations, clamping, and no-op equality.
assert.equal(nav.setSessionWord(session, 1), session);
assert.equal(nav.setSessionWord(session, -5).wordIdx, 0);
assert.equal(nav.setSessionWord(session, 99).wordIdx, words.length - 1);

session = nav.setSessionSense(session, 1, 2);
assert.equal(nav.setSessionSense(session, 1, 2), session);
assert.equal(nav.setSessionSense(session, -1, 0), session);
assert.equal(nav.setSessionSense(session, 99, 0), session);
session = nav.setSessionWord(session, 4);
session = nav.setSessionSense(session, 4, 1);
assert.equal(session.senseByWord[1], 2);
assert.equal(session.senseByWord[4], 1);

session = nav.addSessionSavedKey(session, "1/-1/0/2");
assert.equal(nav.addSessionSavedKey(session, "1/-1/0/2"), session);
assert.deepEqual(session.savedKeys, ["1/-1/0/2"]);

// Non-error explanations cache; error responses are never cached; word explanations are sense-scoped.
const exp = { explained: true, text: "テスト", source: "slm" };
const exp2 = { explained: true, text: "別意味", source: "slm" };
const errExp = { explained: false, text: "", source: "error", error: "timeout" };
assert.equal(nav.setSessionExplanation(session, 1, "word", errExp, "1/-1/0/0"), session);
session = nav.setSessionExplanation(session, 1, "word", exp, "1/-1/0/0");
session = nav.setSessionExplanation(session, 1, "word", exp2, "1/-1/0/1");
assert.deepEqual(session.explanations[nav.explanationKey(1, "word", "1/-1/0/0")], exp);
assert.deepEqual(session.explanations[nav.explanationKey(1, "word", "1/-1/0/1")], exp2);
assert.equal(nav.explanationKey(1, "sentence", "1/-1/0/0"), "1:sentence");

session = nav.setSessionScrollTop(session, "compact", 42);
session = nav.setSessionScrollTop(session, "details", 180, "senses");
session = nav.setSessionScrollTop(session, "details", 95, "kanji");
session = nav.setSessionScrollTop(session, "compact", -10);
assert.equal(session.compactScrollTop, 0);
assert.equal(session.detailsScrollByTab.senses, 180);
assert.equal(session.detailsScrollByTab.kanji, 95);

session = nav.setSessionDetailsTab(session, "grammar");
assert.equal(session.detailsTab, "grammar");
assert.equal(nav.setSessionDetailsTab(session, "grammar"), session);

// Switching words normalizes detailsTab and clears per-tab details scrolls.
const kanjiWord = {
  ...makeWord("漢", true, false),
  lookup: {
    query: "漢",
    entries: [{ kanji: ["漢"], kana: [], senses: [{ glosses: ["kanji"], pos: [] }], id: 2 }],
    kanji: [{ character: "漢", meanings: ["China"], on_readings: ["カン"], kun_readings: [] }],
  },
};
const mixedSession = nav.createCaptureSession(9, "1", {
  raw_text: "漢とあ",
  words: [kanjiWord, makeWord("あ", true, false)],
  image_path: "",
  timestamp: "t",
});
const onKanji = nav.setSessionScrollTop(nav.setSessionDetailsTab(mixedSession, "kanji"), "details", 240, "kanji");
const afterWordStep = nav.setSessionWord(onKanji, 1);
assert.equal(afterWordStep.detailsTab, "senses");
assert.deepEqual(afterWordStep.detailsScrollByTab, { senses: 0, grammar: 0, kanji: 0 });

// replaceSessionResult keeps id/appId, increments resultRev, resets caches and detailsTab.
const updatedResult = { raw_text: "学校へ行った", words: [makeWord("学校", true)], image_path: "", timestamp: "t2" };
const replaced = nav.replaceSessionResult(session, updatedResult);
assert.equal(replaced.id, 7);
assert.equal(replaced.resultRev, 1);
assert.equal(replaced.appId, "3068300");
assert.equal(replaced.wordIdx, 0);
assert.equal(replaced.detailsTab, "senses");
assert.deepEqual(replaced.senseByWord, {});
assert.deepEqual(replaced.savedKeys, []);
assert.deepEqual(replaced.explanations, {});
assert.equal(replaced.compactScrollTop, 0);
assert.deepEqual(replaced.detailsScrollByTab, { senses: 0, grammar: 0, kanji: 0 });

// Word stepping handles normal, wrap, negative index, empty, and all-skipped inputs.
assert.equal(nav.stepWordIndex(words, 1, 1, false), 3);
assert.equal(nav.stepWordIndex(words, 1, 1, true), 4);
assert.equal(nav.stepWordIndex(words, 4, 1, true), 1);
assert.equal(nav.stepWordIndex(words, 1, -1, true), 4);
assert.equal(nav.stepWordIndex([], 0, 1, false), 0);
assert.equal(nav.stepWordIndex([makeWord("は", false, true), makeWord("に", false, true)], -10, 1, false), 1);
assert.equal(nav.stepWordIndex(words, -7, -1, false), 1);

// B press target resolution requires an active session for "details".
assert.equal(nav.resolveBPressTarget(true, true), "details");
assert.equal(nav.resolveBPressTarget(true, false), "overlay");
assert.equal(nav.resolveBPressTarget(false, true), "overlay");

// Details tab helpers handle availability, wrapping, normalization, and focus stepping.
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasGrammarOrSentence: false, hasParticles: false, hasKanji: false }),
  ["senses"]
);
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasGrammarOrSentence: false, hasParticles: true, hasKanji: false }),
  ["senses", "grammar"]
);
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasGrammarOrSentence: false, hasParticles: false, hasKanji: true }),
  ["senses", "kanji"]
);
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasGrammarOrSentence: true, hasParticles: false, hasKanji: true }),
  ["senses", "grammar", "kanji"]
);
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasSenses: false, hasGrammarOrSentence: true, hasParticles: true, hasKanji: false }),
  ["grammar"]
);
assert.deepEqual(
  nav.getAvailableDetailsTabs({ hasSenses: false, hasGrammarOrSentence: false, hasParticles: false, hasKanji: false }),
  ["senses"]
);
assert.equal(nav.stepDetailsTab([], "kanji", 1), "senses");
assert.equal(nav.stepDetailsTab(["senses"], "senses", 1), "senses");
assert.equal(nav.stepDetailsTab(["senses", "grammar"], "kanji", 1), "grammar");
assert.equal(nav.stepDetailsTab(["senses", "grammar", "kanji"], "senses", -1), "kanji");
assert.equal(nav.stepDetailsTab(["senses", "grammar", "kanji"], "kanji", 1), "senses");
assert.equal(nav.normalizeDetailsTab([], "kanji"), "senses");
assert.equal(nav.normalizeDetailsTab(["senses", "grammar"], "kanji"), "senses");
assert.equal(nav.normalizeDetailsTab(["senses", "grammar"], "grammar"), "grammar");
assert.equal(nav.stepFocusIndex(0, 3, -1), 2);
assert.equal(nav.stepFocusIndex(2, 3, 1), 0);
assert.equal(nav.stepFocusIndex(1, 0, 1), 0);
assert.equal(nav.isRepeatableOverlayButton("DPAD_LEFT", false), true);
assert.equal(nav.isRepeatableOverlayButton("DPAD_LEFT", true), false);
assert.equal(nav.isRepeatableOverlayButton("DPAD_RIGHT", true), false);
assert.equal(nav.isRepeatableOverlayButton("DPAD_UP", true), true);
assert.equal(nav.isRepeatableOverlayButton("DPAD_DOWN", true), true);
assert.equal(nav.isRepeatableOverlayButton("L2", false), false);
assert.equal(nav.isRepeatableOverlayButton("R2", true), false);

// Bounded capture history ring: caps at MAX_CAPTURE_HISTORY, clamps without wrap, clears on game switch.
let hist = nav.emptyCaptureHistory();
assert.equal(nav.activeCaptureSession(hist), null);
for (let i = 1; i <= 7; i++) {
  hist = nav.pushCaptureSession(hist, nav.createCaptureSession(i, "42", { raw_text: `s${i}`, words: [], image_path: "", timestamp: `t${i}` }));
}
assert.equal(hist.sessions.length, nav.MAX_CAPTURE_HISTORY);
assert.deepEqual(hist.sessions.map(s => s.id), [3, 4, 5, 6, 7]);
assert.equal(hist.index, 4);
// Each session snapshots only preceding dialogue from the same game (no future lines).
let priorCheck = nav.emptyCaptureHistory();
priorCheck = nav.pushCaptureSession(priorCheck, nav.createCaptureSession(1, "42", { raw_text: "s1", words: [], image_path: "", timestamp: "t1" }));
assert.deepEqual(priorCheck.sessions[0].priorDialogue, []);
priorCheck = nav.pushCaptureSession(priorCheck, nav.createCaptureSession(2, "42", { raw_text: "s2", words: [], image_path: "", timestamp: "t2" }));
assert.deepEqual(priorCheck.sessions[1].priorDialogue, ["s1"]);
assert.deepEqual(hist.sessions[0].priorDialogue, ["s1", "s2"]);
assert.deepEqual(hist.sessions[1].priorDialogue, ["s1", "s2", "s3"]);
assert.deepEqual(hist.sessions[4].priorDialogue, ["s3", "s4", "s5", "s6"]);
assert.equal(nav.stepCaptureHistory(hist, 1), hist);
const prevHist = nav.stepCaptureHistory(hist, -1);
assert.equal(prevHist.index, 3);
assert.equal(nav.activeCaptureSession(prevHist).id, 6);
const updatedHist = nav.updateActiveHistorySession(prevHist, s => nav.addSessionSavedKey(s, "0/-1/0/0"));
assert.deepEqual(updatedHist.sessions[3].savedKeys, ["0/-1/0/0"]);
assert.deepEqual(updatedHist.sessions[4].savedKeys, []);
const newGameHist = nav.pushCaptureSession(updatedHist, nav.createCaptureSession(8, "73", { raw_text: "new", words: [], image_path: "", timestamp: "t8" }));
assert.equal(newGameHist.sessions.length, 1);
assert.equal(newGameHist.index, 0);
assert.equal(newGameHist.sessions[0].id, 8);
assert.equal(nav.clearHistoryIfDifferentApp(newGameHist, "73"), newGameHist);
assert.equal(nav.clearHistoryIfDifferentApp(newGameHist, "99").sessions.length, 0);

// Container-scoped scroll offset math keeps items visible without scrolling outer hosts.
assert.equal(nav.computeScrollOffsetForItem(100, 200, 140, 40, 6), 100);
assert.equal(nav.computeScrollOffsetForItem(100, 200, 80, 40, 6), 74);
assert.equal(nav.computeScrollOffsetForItem(0, 200, 210, 40, 6), 56);
assert.equal(nav.computeScrollOffsetForItem(50, 100, 120, 140, 6), 114);
assert.equal(nav.computeScrollOffsetForItem(-20, 200, 2, 20, 6), 0);
assert.equal(nav.computeScrollOffsetForItem(40, 0, 120, 20, 6), 40);

// Context sentence window picks a compact slice centered around the selected word.
assert.deepEqual(nav.buildContextSentenceWindow([], 0, 20), {
  startIdx: 0,
  endIdx: -1,
  hasBefore: false,
  hasAfter: false,
});
const longWords = ["教師", "や", "生徒", "の", "目", "に", "付き", "にくい", "この", "場所", "は", "夏", "に", "なる", "と", "林", "が", "美しい"].map(
  (s) => makeWord(s, true, false)
);
const shortWin = nav.buildContextSentenceWindow(words, 1, 20);
assert.deepEqual(shortWin, { startIdx: 0, endIdx: 4, hasBefore: false, hasAfter: false });
const startWin = nav.buildContextSentenceWindow(longWords, 0, 10);
assert.equal(startWin.startIdx, 0);
assert.equal(startWin.hasBefore, false);
assert.equal(startWin.hasAfter, true);
assert.ok(startWin.endIdx > 0 && startWin.endIdx < longWords.length - 1);
const midWin = nav.buildContextSentenceWindow(longWords, 9, 10);
assert.ok(midWin.startIdx <= 9 && midWin.endIdx >= 9);
assert.equal(midWin.hasBefore, true);
assert.equal(midWin.hasAfter, true);
const endWin = nav.buildContextSentenceWindow(longWords, longWords.length - 1, 10);
assert.equal(endWin.endIdx, longWords.length - 1);
assert.equal(endWin.hasBefore, true);
assert.equal(endWin.hasAfter, false);

console.log("OverlayNav state tests passed.");
