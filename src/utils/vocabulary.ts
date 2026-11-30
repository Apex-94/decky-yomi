import { call } from "./diagnostics";
import type { DictEntry, DictSense, WordInfo, WordResult } from "./types";

export interface EntryChoice {
  word: WordInfo;
  entry: DictEntry;
}

export interface SenseChoice {
  word: WordInfo;
  entry: DictEntry;
  sense: DictSense;
  senseIndex: number;
  entryIndex: number;
  componentIndex: number;
}

export function entryChoices(result?: WordResult): EntryChoice[] {
  if (!result) return [];
  return [result, ...(result.components ?? [])].flatMap(part =>
    (part.lookup?.entries ?? []).map(entry => ({ word: part.word, entry }))
  );
}

export function senseChoices(result?: WordResult): SenseChoice[] {
  if (!result) return [];
  const parts = [result, ...(result.components ?? [])];
  const choices: SenseChoice[] = [];
  parts.forEach((part, idx) => {
    const componentIndex = idx - 1;
    (part.lookup?.entries ?? []).forEach((entry, entryIndex) => {
      (entry.senses ?? []).forEach((sense, senseIndex) => {
        choices.push({
          word: part.word,
          entry,
          sense,
          senseIndex,
          entryIndex,
          componentIndex,
        });
      });
    });
  });
  return choices;
}

export function senseSaveKey(choice: SenseChoice, wordIdx: number): string {
  return `${wordIdx}/${choice.componentIndex}/${choice.entryIndex}/${choice.senseIndex}`;
}

export function cardFields({ word, entry }: EntryChoice, sentence: string): [string, string, string, string, string, string] {
  return [
    entry.headword ?? entry.kanji[0] ?? entry.kana[0] ?? word.surface,
    entry.reading ?? entry.kana[0] ?? word.reading,
    entry.senses.map(s => s.glosses.join(", ")).join("; "),
    word.pos, sentence, "",
  ];
}

export function senseCardFields(
  { word, entry, sense }: SenseChoice,
  sentence: string
): [string, string, string, string, string, string] {
  const pos = sense.pos?.length ? sense.pos.join(", ") : word.pos;
  return [
    entry.headword ?? entry.kanji[0] ?? entry.kana[0] ?? word.surface,
    entry.reading ?? entry.kana[0] ?? word.reading,
    sense.glosses.join(", "),
    pos,
    sentence,
    "",
  ];
}

export async function saveChoice(choice: EntryChoice, sentence: string) {
  const fields = cardFields(choice, sentence);
  const result = await call<typeof fields, { saved: boolean; error?: string }>("save_word", ...fields);
  if (!result.saved) throw new Error(result.error || "Could not save vocabulary");
}

export async function saveSenseChoice(choice: SenseChoice, sentence: string) {
  const fields = senseCardFields(choice, sentence);
  const result = await call<typeof fields, { saved: boolean; error?: string }>("save_word", ...fields);
  if (!result.saved) throw new Error(result.error || "Could not save vocabulary");
}

export async function saveUnknownWord(word: WordInfo, sentence: string) {
  const fields: [string, string, string, string, string, string] = [
    word.surface,
    word.reading,
    "",
    word.pos,
    sentence,
    "",
  ];
  const result = await call<typeof fields, { saved: boolean; error?: string }>("save_word", ...fields);
  if (!result.saved) throw new Error(result.error || "Could not save vocabulary");
}
