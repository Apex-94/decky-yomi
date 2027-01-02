import { surfaceReading } from "./readings";
import type { WordInfo, WordResult } from "./types";

export function toHiragana(text: string): string {
  return text.replace(/[ァ-ヶヽヾ]/g, (kana) =>
    String.fromCharCode(kana.charCodeAt(0) - 0x60)
  );
}

const KANA_CHAR_RE = /^[ぁ-ゖァ-ヶー]$/;
const KATAKANA_ONLY_RE = /^[ァ-ヶー・]+$/;
const TRAILING_PUNCT_RE = /^[、。！？」』）］｝〉》】…・〜～，．：；!?.,:;)]+$/;
const OPENING_BRACKET_RE = /^[「『（［｛〈《【(]+$/;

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
