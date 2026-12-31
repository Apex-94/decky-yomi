import type { WordInfo } from "./types";

export function surfaceReading({ surface, reading }: WordInfo): string {
  const toHiragana = (text: string) => text.replace(/[ァ-ヶヽヾ]/g,
    kana => String.fromCharCode(kana.charCodeAt(0) - 0x60));
  const annotation = toHiragana(reading);
  return annotation === toHiragana(surface) ? "" : annotation;
}

// Keep the dictionary's transitivity and custom labels while shortening
// the technical tags that crowd the word and sense rows.
export function displayPartOfSpeech(tags: string[] = [], fallback = ""): string {
  const labels = tags.length ? tags : [fallback.split(",")[0]];
  return labels.map((tag) => {
    if (/^noun \(common\)(?: \(futsuumeishi\))?$/i.test(tag)) return "Noun";
    if (/^Godan verb with '.+' ending$/i.test(tag)) return "Group 1 verb";
    if (/^Ichidan verb$/i.test(tag)) return "Group 2 verb";
    if (tag === "助詞") return "Particle";
    return tag;
  }).join(", ");
}
