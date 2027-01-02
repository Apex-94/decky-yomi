import { surfaceReading } from "./readings";
import type { DictEntry, DictSense, WordInfo, WordResult } from "./types";

export function toHiragana(text: string): string {
  return text.replace(/[ァ-ヶヽヾ]/g, (kana) =>
    String.fromCharCode(kana.charCodeAt(0) - 0x60)
  );
}

const KANA_CHAR_RE = /^[ぁ-ゖァ-ヶー]$/;
const KATAKANA_ONLY_RE = /^[ァ-ヶー・]+$/;
const TRAILING_PUNCT_RE = /^[、。！？」』）］｝〉》】…・〜～，．：；!?.,:;)]+$/;
const OPENING_BRACKET_RE = /^[「『（［｛〈《【(]+$/;
const DICT_SOURCE_PREFIX_RE = /^dict:(.+)$/i;

export function isKatakanaOnly(text: string): boolean {
  return KATAKANA_ONLY_RE.test(text);
}

export function isTrailingPunct(text: string): boolean {
  return TRAILING_PUNCT_RE.test(text);
}

export function isOpeningBracket(text: string): boolean {
  return OPENING_BRACKET_RE.test(text);
}

export function isInteractiveToken(wordResult: Pick<WordResult, "skipped" | "grammar">): boolean {
  return !(wordResult.skipped && !wordResult.grammar);
}

export interface ParticleContext {
  prev: string;
  surface: string;
  next: string;
  leadingEllipsis: boolean;
  trailingEllipsis: boolean;
}

export function getParticleContext(
  words: ReadonlyArray<Pick<WordResult, "word">>,
  idx: number
): ParticleContext | null {
  const target = words[idx];
  if (!target) return null;
  const prev = idx > 0 ? words[idx - 1]?.word.surface || "" : "";
  const next = idx + 1 < words.length ? words[idx + 1]?.word.surface || "" : "";
  if (!prev && !next) return null;
  return {
    prev,
    surface: target.word.surface,
    next,
    leadingEllipsis: idx > 1,
    trailingEllipsis: idx + 2 < words.length,
  };
}

export interface RubySegment {
  text: string;
  rt?: string;
}

/**
 * Split a word surface and reading into okurigana-trimmed `<ruby>` segments.
 * Pure kana words return a single plain segment with no `<rt>`.
 * Iteration mark `々` stays attached to its kanji base.
 */
export function rubySegments(surface: string, reading: string): RubySegment[] {
  if (!surface) return [];
  const normReading = reading ? toHiragana(reading) : "";
  if (!normReading || toHiragana(surface) === normReading) {
    return [{ text: surface }];
  }

  let sStart = 0;
  let rStart = 0;
  while (
    sStart < surface.length &&
    rStart < normReading.length &&
    KANA_CHAR_RE.test(surface[sStart]) &&
    toHiragana(surface[sStart]) === normReading[rStart]
  ) {
    sStart++;
    rStart++;
  }

  let sEnd = surface.length;
  let rEnd = normReading.length;
  while (
    sEnd > sStart &&
    rEnd > rStart &&
    KANA_CHAR_RE.test(surface[sEnd - 1]) &&
    toHiragana(surface[sEnd - 1]) === normReading[rEnd - 1]
  ) {
    sEnd--;
    rEnd--;
  }

  if (sStart >= sEnd || rStart >= rEnd) {
    return [{ text: surface, rt: normReading }];
  }

  const out: RubySegment[] = [];
  if (sStart > 0) out.push({ text: surface.slice(0, sStart) });
  out.push({ text: surface.slice(sStart, sEnd), rt: normReading.slice(rStart, rEnd) });
  if (sEnd < surface.length) out.push({ text: surface.slice(sEnd) });
  return out;
}

export interface HeadwordDisplay {
  surface: string;
  primaryReading: string;
  showArrow: boolean;
  headword: string;
  arrowReading: string;
}

/**
 * Format surface, optional dictionary base arrow, and deduplicated kana readings.
 * When the selected dictionary entry shares the same spelling as the surface,
 * its reading is authoritative so alternate readings (e.g. 生物(なまもの)) match
 * the definition and what is saved to vocabulary.
 */
export function formatHeadwordDisplay(
  word: WordInfo,
  entryHeadword?: string,
  entryReading?: string
): HeadwordDisplay {
  const surface = word.surface;
  const normSurface = toHiragana(surface);
  const surfRead = surfaceReading(word);
  const headword = entryHeadword || surface;
  const normHeadword = toHiragana(headword);
  const normEntryRead = entryReading ? toHiragana(entryReading) : "";
  const headwordRead =
    normEntryRead && normEntryRead !== normHeadword ? normEntryRead : "";

  const showArrow = headword !== surface;
  const primaryReading = showArrow ? surfRead : headwordRead || surfRead;
  const arrowReading =
    showArrow &&
    headwordRead &&
    headwordRead !== primaryReading &&
    headwordRead !== normSurface
      ? headwordRead
      : "";

  return {
    surface,
    primaryReading,
    showArrow,
    headword,
    arrowReading,
  };
}

export interface PosAndSources {
  pos: string;
  sources: string[];
}

/**
 * Separate backend custom-dictionary attribution tags (`dict:<name>`) from
 * grammatical POS labels, compacting POS to at most 2 concise plain English tags.
 */
export function splitPosAndSources(raw: string | string[] | undefined): PosAndSources {
  const parts = Array.isArray(raw)
    ? raw
    : typeof raw === "string"
    ? raw.split(",")
    : [];

  const sources: string[] = [];
  const tags: string[] = [];
  let hasVerb = false;
  let verbTrans: "trans." | "intrans." | null = null;

  const pushUnique = (list: string[], label: string) => {
    if (label && !list.includes(label)) list.push(label);
  };

  for (const rawTag of parts) {
    const tag = rawTag.trim();
    if (!tag || tag === "unknown") continue;

    const dictMatch = DICT_SOURCE_PREFIX_RE.exec(tag);
    if (dictMatch) {
      pushUnique(sources, dictMatch[1].trim());
      continue;
    }

    const low = tag.toLowerCase();

    if (low === "intransitive verb" || low.includes("intransitive")) {
      hasVerb = true;
      verbTrans = "intrans.";
      continue;
    }
    if (low === "transitive verb" || low.includes("transitive")) {
      hasVerb = true;
      if (!verbTrans) verbTrans = "trans.";
      continue;
    }
    if (
      low.includes("godan verb") ||
      low.includes("ichidan verb") ||
      low.includes("suru verb") ||
      low.includes("kuru verb") ||
      low.includes("irregular verb") ||
      low.includes("nidan verb") ||
      low.includes("yodan verb") ||
      low === "verb" ||
      low === "動詞"
    ) {
      hasVerb = true;
      continue;
    }
    if (
      low.includes("proper noun") ||
      low.includes("given name") ||
      low.includes("surname") ||
      low.includes("place name") ||
      low.includes("person name") ||
      low.includes("organization") ||
      low.includes("company name") ||
      low.includes("product name") ||
      low.includes("work of art") ||
      low === "固有名詞"
    ) {
      const nounIdx = tags.indexOf("noun");
      if (nounIdx >= 0) tags.splice(nounIdx, 1);
      pushUnique(tags, "name");
      continue;
    }
    if (low.includes("pronoun") || low === "代名詞") {
      pushUnique(tags, "pron.");
      continue;
    }
    if (
      low.includes("adjectival noun") ||
      low.includes("quasi-adjective") ||
      low.includes("na-adjective") ||
      low === "形容動詞" ||
      low === "形状詞"
    ) {
      pushUnique(tags, "な-adj.");
      continue;
    }
    if (
      low.includes("keiyoushi") ||
      low.includes("i-adjective") ||
      low.includes("kari adjective") ||
      low.includes("ku adjective") ||
      low === "adjective" ||
      low === "形容詞"
    ) {
      pushUnique(tags, "い-adj.");
      continue;
    }
    if (
      low.includes("pre-noun adjectival") ||
      low.includes("no-adjective") ||
      low.includes("rentaishi") ||
      low === "連体詞"
    ) {
      pushUnique(tags, "adj.");
      continue;
    }
    if (low.includes("adverb") || low === "副詞") {
      pushUnique(tags, "adv.");
      continue;
    }
    if (low.includes("particle") || low === "助詞") {
      pushUnique(tags, "part.");
      continue;
    }
    if (low.includes("expression")) {
      pushUnique(tags, "expr.");
      continue;
    }
    if (low.includes("conjunction") || low === "接続詞") {
      pushUnique(tags, "conj.");
      continue;
    }
    if (low.includes("auxiliary") || low === "助動詞") {
      pushUnique(tags, "aux.");
      continue;
    }
    if (low.includes("counter") || low === "助数詞") {
      pushUnique(tags, "counter");
      continue;
    }
    if (low.includes("interjection") || low === "感動詞") {
      pushUnique(tags, "interj.");
      continue;
    }
    if (low.includes("prefix") || low === "接頭辞") {
      pushUnique(tags, "prefix");
      continue;
    }
    if (low.includes("suffix") || low === "接尾辞") {
      pushUnique(tags, "suffix");
      continue;
    }
    if (low.includes("noun") || low === "名詞") {
      pushUnique(tags, "noun");
      continue;
    }
    if (low === "記号" || low === "補助記号" || low.includes("punctuation")) {
      continue;
    }

    const stripped = tag.replace(/\s*\([^)]*\)/g, "").trim();
    if (stripped && /^[A-Za-z0-9.\s-]+$/.test(stripped) && stripped.length <= 14) {
      pushUnique(tags, stripped.toLowerCase());
    }
  }

  let pos: string;
  if (hasVerb) {
    const out = ["verb"];
    if (verbTrans) out.push(verbTrans);
    else if (tags.length > 0 && tags[0] !== "verb") out.push(tags[0]);
    pos = out.join(" · ");
  } else {
    pos = tags.slice(0, 2).join(" · ");
  }

  return { pos, sources };
}

export function compactPos(raw: string | string[] | undefined): string {
  return splitPosAndSources(raw).pos;
}

export interface SenseChoiceLike {
  word: WordInfo;
  entry: Pick<DictEntry, "headword" | "reading" | "kanji" | "kana">;
  sense: Pick<DictSense, "glosses" | "pos">;
  senseIndex: number;
  entryIndex: number;
  componentIndex: number;
}

/** The row already labels the whole word. Components need their own reading. */
export function formatSenseLabel(
  { word, entry, componentIndex }: Pick<SenseChoiceLike, "word" | "entry" | "componentIndex">,
  rowReading: string,
  showReadings: boolean
): string {
  const display = formatHeadwordDisplay(
    word,
    entry.headword || entry.kanji[0] || entry.kana[0],
    entry.reading || entry.kana[0]
  );
  const component = componentIndex >= 0;
  const annotate = (text: string, reading: string) =>
    showReadings && reading ? `${text}(${reading})` : text;

  if (display.showArrow) {
    const prefix = component ? annotate(display.surface, display.primaryReading) + " " : "";
    return `${prefix}→ ${annotate(display.headword, display.arrowReading)}`;
  }
  if (!component && (!showReadings || !display.primaryReading || display.primaryReading === rowReading)) {
    return "";
  }
  return annotate(display.headword, display.primaryReading);
}

export interface SenseGroupItem<T extends SenseChoiceLike> {
  choice: T;
  cIdx: number;
  pos: string;
  sources: string[];
}

export interface SenseGroup<T extends SenseChoiceLike> {
  key: string;
  headword: string;
  reading: string;
  showReading: boolean;
  componentSurface: string;
  dominantPos: string;
  sources: string[];
  items: SenseGroupItem<T>[];
}

/**
 * Group contiguous dictionary senses by `(componentIndex, entryIndex)` while
 * preserving alternate dictionary readings (e.g. 生物(なまもの)) and dictionary
 * source attributions separately from grammatical POS labels.
 */
export function groupSensesByEntry<T extends SenseChoiceLike>(
  choices: ReadonlyArray<T>,
  selectedWord: Pick<WordResult, "word">
): SenseGroup<T>[] {
  const groups: SenseGroup<T>[] = [];
  const detailSurfRead = surfaceReading(selectedWord.word);

  choices.forEach((choice, cIdx) => {
    const chHw = formatHeadwordDisplay(
      choice.word,
      choice.entry.headword || choice.entry.kanji[0] || choice.entry.kana[0],
      choice.entry.reading || choice.entry.kana[0]
    );
    const { pos, sources } = splitPosAndSources(
      choice.sense.pos?.length ? choice.sense.pos : choice.word.pos
    );
    const groupKey = `${choice.componentIndex}:${choice.entryIndex}`;
    const last = groups[groups.length - 1];
    if (last && last.key === groupKey) {
      last.items.push({ choice, cIdx, pos, sources });
      return;
    }
    const rawReading = chHw.arrowReading || (!chHw.showArrow ? chHw.primaryReading : "");
    const showReading = Boolean(rawReading && rawReading !== detailSurfRead);
    groups.push({
      key: groupKey,
      headword: chHw.headword,
      reading: rawReading,
      showReading,
      componentSurface: choice.componentIndex >= 0 ? choice.word.surface : "",
      dominantPos: pos,
      sources,
      items: [{ choice, cIdx, pos, sources }],
    });
  });

  return groups;
}

export interface SentenceTokenItem {
  idx: number;
  wordResult: WordResult;
  start: number;
  end: number;
  gap: string;
  joinPrev: boolean;
  joinNext: boolean;
}

export interface SentenceGroup {
  items: SentenceTokenItem[];
  nowrap: boolean;
}

/**
 * Group tokenized words so trailing punctuation glues onto the preceding word and
 * opening brackets glue onto the following word (`禁則処理`), while flagging
 * gapless adjacent katakana tokens (e.g. `ウインド` + `ベル`) for seamless styling.
 */
export function groupSentenceTokens(
  rawText: string,
  words: WordResult[]
): { groups: SentenceGroup[]; trailingText: string } {
  const flat: SentenceTokenItem[] = [];
  let prevEnd = 0;

  for (let idx = 0; idx < words.length; idx++) {
    const wordResult = words[idx];
    const start = typeof wordResult.word.start === "number" ? wordResult.word.start : prevEnd;
    const end =
      typeof wordResult.word.end === "number"
        ? wordResult.word.end
        : start + wordResult.word.surface.length;
    const gap = start > prevEnd ? rawText.slice(prevEnd, start) : "";
    prevEnd = Math.max(prevEnd, end);

    flat.push({
      idx,
      wordResult,
      start,
      end,
      gap,
      joinPrev: false,
      joinNext: false,
    });
  }

  for (let i = 1; i < flat.length; i++) {
    const prev = flat[i - 1];
    const cur = flat[i];
    if (
      cur.gap === "" &&
      !prev.wordResult.skipped &&
      !cur.wordResult.skipped &&
      isKatakanaOnly(prev.wordResult.word.surface) &&
      isKatakanaOnly(cur.wordResult.word.surface)
    ) {
      prev.joinNext = true;
      cur.joinPrev = true;
    }
  }

  const groups: SentenceGroup[] = [];
  let i = 0;
  while (i < flat.length) {
    const items: SentenceTokenItem[] = [];

    while (
      i < flat.length &&
      flat[i].wordResult.skipped &&
      !flat[i].wordResult.grammar &&
      isOpeningBracket(flat[i].wordResult.word.surface)
    ) {
      items.push(flat[i]);
      i++;
    }

    if (i < flat.length) {
      items.push(flat[i]);
      i++;
      while (i < flat.length && flat[i - 1].joinNext) {
        items.push(flat[i]);
        i++;
      }
    }

    while (
      i < flat.length &&
      flat[i].wordResult.skipped &&
      !flat[i].wordResult.grammar &&
      flat[i].gap === "" &&
      isTrailingPunct(flat[i].wordResult.word.surface)
    ) {
      items.push(flat[i]);
      i++;
    }

    if (items.length > 0) {
      groups.push({
        items,
        nowrap: items.length > 1,
      });
    }
  }

  const trailingText = prevEnd < rawText.length ? rawText.slice(prevEnd) : "";
  return { groups, trailingText };
}
