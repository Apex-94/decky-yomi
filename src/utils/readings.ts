import type { WordInfo } from "./types";

export function surfaceReading({ surface, reading, game_reading }: WordInfo): string {
  const toHiragana = (text: string) => text.replace(/[ァ-ヶヽヾ]/g,
    kana => String.fromCharCode(kana.charCodeAt(0) - 0x60));
  const annotation = toHiragana(game_reading || reading);
  return annotation === toHiragana(surface) ? "" : annotation;
}
