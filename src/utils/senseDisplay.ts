// Pure, stateless dictionary sense grouping, deduplication, and source formatting.
// Keeps canonical SenseChoice indices intact so save keys remain stable across views.
import type { SenseChoice } from "./vocabulary";
import type { WordResult } from "./types";

export type SenseGroupKind = "primary" | "other_reading" | "dictionary" | "word_part";

export interface GroupedSense {
  canonicalIndex: number;
  choice: SenseChoice;
  group: SenseGroupKind;
  headword: string;
  reading: string;
  alternateReadings: string[];
  glossText: string;
  posTags: string[];
  sources: string[];
  isCustomDict: boolean;
  /** 1-based index within the group for clear numbering without resetting randomly. */
  groupPosition: number;
}

export interface GroupedSenseSections {
  primary: GroupedSense[];
  otherReadings: GroupedSense[];
  dictionarySources: GroupedSense[];
  wordParts: GroupedSense[];
  ordered: GroupedSense[];
  /** Total raw SenseChoice rows before collapsing duplicates. */
  rawCount: number;
  /** Number of duplicate rows merged while preserving sources/readings. */
  collapsedCount: number;
}

export function normalizeReadingKana(input: string): string {
  let out = "";
  for (const ch of input.trim()) {
    const code = ch.charCodeAt(0);
    // Katakana U+30A1..U+30F6 -> Hiragana U+3041..U+3096
    out += code >= 0x30a1 && code <= 0x30f6 ? String.fromCharCode(code - 0x60) : ch;
  }
  return out;
}

export function isCustomDictTag(tag: string): boolean {
  return tag.startsWith("dict:");
}

export function formatDictSourceLabel(tag: string): string {
  const raw = isCustomDictTag(tag) ? tag.slice(5) : tag;
  return raw.replace(/_+/g, " ").trim();
}

export function choiceHeadwordAndReading(
  choice: SenseChoice,
  fallbackSurface: string
): { headword: string; reading: string } {
  const headword =
    choice.entry.headword ||
    choice.entry.kanji[0] ||
    choice.entry.kana[0] ||
    fallbackSurface;
  const reading = choice.entry.reading || choice.entry.kana[0] || "";
  return { headword, reading };
}

function splitPosAndSources(pos: string[]): { posTags: string[]; sources: string[]; isCustomDict: boolean } {
  const posTags: string[] = [];
  const sources: string[] = [];
  let isCustomDict = false;
  for (const tag of pos) {
    if (!tag || tag === "unknown") continue;
    if (isCustomDictTag(tag)) {
      isCustomDict = true;
      const formatted = formatDictSourceLabel(tag);
      if (formatted && !sources.includes(formatted)) sources.push(formatted);
    } else if (!posTags.includes(tag)) {
      posTags.push(tag);
    }
  }
  return { posTags, sources, isCustomDict };
}

function normalizeGlossKey(glosses: string[]): string {
  return glosses
    .map((g) => g.trim().toLowerCase().replace(/\s+/g, " "))
    .filter(Boolean)
    .join(" | ");
}

function dedupeKey(
  componentIndex: number,
  headword: string,
  glosses: string[],
  posTags: string[],
  isCustomDict: boolean
): string {
  const normPos = posTags
    .map((p) => p.trim().toLowerCase())
    .sort()
    .join(",");
  return `${componentIndex}\u0000${isCustomDict ? "d" : "j"}\u0000${headword.trim()}\u0000${normPos}\u0000${normalizeGlossKey(glosses)}`;
}

function pushWithDedupe(
  target: GroupedSense[],
  seen: Map<string, GroupedSense>,
  row: Omit<GroupedSense, "groupPosition">,
  key: string
): boolean {
  const existing = seen.get(key);
  if (existing) {
    for (const src of row.sources) {
      if (!existing.sources.includes(src)) existing.sources.push(src);
    }
    if (
      row.reading &&
      normalizeReadingKana(row.reading) !== normalizeReadingKana(existing.reading) &&
      !existing.alternateReadings.some(
        (r) => normalizeReadingKana(r) === normalizeReadingKana(row.reading)
      )
    ) {
      existing.alternateReadings.push(row.reading);
    }
    return false;
  }
  const entry: GroupedSense = { ...row, groupPosition: target.length + 1 };
  seen.set(key, entry);
  target.push(entry);
  return true;
}

export function groupSenseChoices(
  choices: SenseChoice[],
  fallbackSurface: string,
  sentenceReading: string
): GroupedSenseSections {
  if (choices.length === 0) {
    return {
      primary: [],
      otherReadings: [],
      dictionarySources: [],
      wordParts: [],
      ordered: [],
      rawCount: 0,
      collapsedCount: 0,
    };
  }

  const wholeChoices = choices
    .map((choice, canonicalIndex) => ({ choice, canonicalIndex }))
    .filter(({ choice }) => choice.componentIndex < 0);

  const wholeNonCustom = wholeChoices.filter(({ choice }) => {
    const rawPos = choice.sense.pos?.length ? choice.sense.pos : [choice.word.pos];
    return !rawPos.some(isCustomDictTag);
  });

  const normSent = normalizeReadingKana(sentenceReading);
  const matchingReadingEntry = normSent
    ? wholeNonCustom.find(({ choice }) => {
        const { reading } = choiceHeadwordAndReading(choice, fallbackSurface);
        return normalizeReadingKana(reading) === normSent;
      })
    : undefined;
  const fallbackPrimaryEntry = wholeNonCustom[0] ?? wholeChoices[0];
  const primaryReadingRaw = matchingReadingEntry
    ? choiceHeadwordAndReading(matchingReadingEntry.choice, fallbackSurface).reading
    : fallbackPrimaryEntry
    ? choiceHeadwordAndReading(fallbackPrimaryEntry.choice, fallbackSurface).reading
    : "";
  const primaryReadingNorm = normalizeReadingKana(primaryReadingRaw);

  const primary: GroupedSense[] = [];
  const otherReadings: GroupedSense[] = [];
  const dictionarySources: GroupedSense[] = [];
  const wordParts: GroupedSense[] = [];
  const seenPrimary = new Map<string, GroupedSense>();
  const seenOther = new Map<string, GroupedSense>();
  const seenDict = new Map<string, GroupedSense>();
  const seenParts = new Map<string, GroupedSense>();

  const hasNonCustomWhole = wholeNonCustom.length > 0;
  let collapsedCount = 0;

  choices.forEach((choice, canonicalIndex) => {
    const { headword, reading } = choiceHeadwordAndReading(choice, fallbackSurface);
    const rawPos = choice.sense.pos?.length ? choice.sense.pos : choice.word.pos ? [choice.word.pos] : [];
    const { posTags, sources, isCustomDict } = splitPosAndSources(rawPos);
    const effectiveSources = isCustomDict ? sources : ["JMDict"];
    const glossText = choice.sense.glosses.join(", ");
    const key = dedupeKey(choice.componentIndex, headword, choice.sense.glosses, posTags, isCustomDict);

    let added = true;
    if (choice.componentIndex >= 0) {
      added = pushWithDedupe(
        wordParts,
        seenParts,
        {
          canonicalIndex,
          choice,
          group: "word_part",
          headword,
          reading,
          alternateReadings: [],
          glossText,
          posTags,
          sources: effectiveSources,
          isCustomDict,
        },
        key
      );
    } else if (isCustomDict && hasNonCustomWhole) {
      added = pushWithDedupe(
        dictionarySources,
        seenDict,
        {
          canonicalIndex,
          choice,
          group: "dictionary",
          headword,
          reading,
          alternateReadings: [],
          glossText,
          posTags,
          sources: effectiveSources,
          isCustomDict,
        },
        key
      );
    } else if (
      primaryReadingNorm &&
      normalizeReadingKana(reading) &&
      normalizeReadingKana(reading) !== primaryReadingNorm
    ) {
      added = pushWithDedupe(
        otherReadings,
        seenOther,
        {
          canonicalIndex,
          choice,
          group: "other_reading",
          headword,
          reading,
          alternateReadings: [],
          glossText,
          posTags,
          sources: effectiveSources,
          isCustomDict,
        },
        key
      );
    } else {
      added = pushWithDedupe(
        primary,
        seenPrimary,
        {
          canonicalIndex,
          choice,
          group: "primary",
          headword,
          reading,
          alternateReadings: [],
          glossText,
          posTags,
          sources: effectiveSources,
          isCustomDict,
        },
        key
      );
    }
    if (!added) collapsedCount += 1;
  });

  // Safety fallback: if every non-custom entry landed in otherReadings (e.g. unusual reading mismatch), promote them.
  if (primary.length === 0 && otherReadings.length > 0) {
    primary.push(
      ...otherReadings.map((row, idx) => ({
        ...row,
        group: "primary" as const,
        groupPosition: idx + 1,
      }))
    );
    otherReadings.length = 0;
  }

  return {
    primary,
    otherReadings,
    dictionarySources,
    wordParts,
    ordered: [...primary, ...otherReadings, ...dictionarySources, ...wordParts],
    rawCount: choices.length,
    collapsedCount,
  };
}

export function findGroupedSenseIndex(ordered: GroupedSense[], canonicalIndex: number): number {
  const exact = ordered.findIndex((row) => row.canonicalIndex === canonicalIndex);
  return exact >= 0 ? exact : 0;
}

export function senseGroupCounterLabel(row: GroupedSense | undefined, sections: GroupedSenseSections): string {
  if (!row) return "";
  if (row.group === "primary") {
    const extra = sections.ordered.length - sections.primary.length;
    if (sections.primary.length === 1 && extra > 0) {
      return `Sense 1/1 (+${extra})`;
    }
    return `Sense ${row.groupPosition}/${sections.primary.length}`;
  }
  if (row.group === "other_reading") return `Other ${row.groupPosition}/${sections.otherReadings.length}`;
  if (row.group === "dictionary") return `Dict ${row.groupPosition}/${sections.dictionarySources.length}`;
  return `Part ${row.groupPosition}/${sections.wordParts.length}`;
}

export function isSaveTargetDistinctFromSentence(
  choice: SenseChoice | undefined,
  surface: string,
  sentenceReading: string
): boolean {
  if (!choice) return false;
  const { headword, reading } = choiceHeadwordAndReading(choice, surface);
  if (headword && headword !== surface) return true;
  const normSent = normalizeReadingKana(sentenceReading);
  const normSel = normalizeReadingKana(reading);
  return Boolean(normSent && normSel && normSent !== normSel);
}

export function truncatePreviewText(text: string, maxChars = 42): string {
  const clean = text.replace(/\s+/g, " ").trim();
  if (clean.length <= maxChars) return clean;
  return `${clean.slice(0, maxChars - 1).trimEnd()}…`;
}

const COMPACT_POS_RULES: Array<[RegExp, string]> = [
  [/auxiliary verb|助動詞/i, "Aux verb"],
  [/\badverb\b|副詞/i, "Adverb"],
  [/adjectival nouns?|na-adjective|形状詞|形容動詞/i, "Na-adj"],
  [/adjective \(keiyoushi\)|i-adjective|\badjective\b|形容詞/i, "Adjective"],
  [/interjection|expressions? \(phrases|感動詞/i, "Expression"],
  [/\bpronoun\b|代名詞/i, "Pronoun"],
  [/proper noun|固有名詞/i, "Proper noun"],
  [/\bnoun\b|futsuumeishi|名詞/i, "Noun"],
  [/godan verb|ichidan verb|suru verb|kuru verb|\bverb\b|動詞/i, "Verb"],
  [/\bparticle\b|助詞/i, "Particle"],
  [/\bconjunction\b|接続詞/i, "Conjunction"],
  [/\bprefix\b|接頭辞/i, "Prefix"],
  [/\bsuffix\b|接尾辞/i, "Suffix"],
  [/\bcounter\b|助数詞/i, "Counter"],
  [/\bnumeric\b|\bnumber\b|数詞/i, "Number"],
];

export function formatCompactPos(posTags: string[], fallbackPos = ""): string {
  const candidates = posTags.length > 0 ? posTags : fallbackPos ? [fallbackPos] : [];
  for (const raw of candidates) {
    if (!raw || raw === "unknown") continue;
    if (isCustomDictTag(raw)) return formatDictSourceLabel(raw);
    for (const [pattern, label] of COMPACT_POS_RULES) {
      if (pattern.test(raw)) return label;
    }
    const short = raw.split(/[（(,]/)[0].trim();
    if (short) return truncatePreviewText(short, 20);
  }
  return "";
}

const PUNCTUATION_ONLY_RE = /^[、。,.!！?？「」『』（）()・…―ー\s]+$/;

export interface ParticleContextParts {
  before: string;
  surface: string;
  after: string;
}

export function buildParticleContextParts(
  words: WordResult[],
  particleIdx: number,
  maxNeighborChars = 5
): ParticleContextParts {
  const current = words[particleIdx];
  if (!current) return { before: "", surface: "", after: "" };

  let before = "";
  for (let i = particleIdx - 1; i >= 0; i--) {
    const s = words[i].word.surface.trim();
    if (!s || PUNCTUATION_ONLY_RE.test(s)) continue;
    before = s.length > maxNeighborChars ? `…${s.slice(-maxNeighborChars)}` : s;
    break;
  }

  let after = "";
  for (let i = particleIdx + 1; i < words.length; i++) {
    const s = words[i].word.surface.trim();
    if (!s || PUNCTUATION_ONLY_RE.test(s)) continue;
    after = s.length > maxNeighborChars ? `${s.slice(0, maxNeighborChars)}…` : s;
    break;
  }

  return { before, surface: current.word.surface, after };
}
