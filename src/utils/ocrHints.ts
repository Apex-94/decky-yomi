import { call } from "./diagnostics";
import type { AnalysisResult, OcrHint } from "./types";

export async function flipOcrHint(result: AnalysisResult, hint: OcrHint) {
  // Python reports Unicode code points. JS string offsets count UTF-16 units.
  const chars = Array.from(result.raw_text);
  if (chars.slice(hint.start, hint.end).join("") !== hint.original) return;
  const size = Array.from(hint.replacement).length;
  const delta = size - (hint.end - hint.start);
  chars.splice(hint.start, hint.end - hint.start, hint.replacement);
  const text = chars.join("");
  const updated = await call<[string, string, null, boolean], AnalysisResult>(
    "analyze_text", text, result.image_path || "", null, false
  );
  if (!updated || updated.error || updated.raw_text !== text) return;
  const soft_hints = result.soft_hints?.map((h) => {
    if (h.start === hint.start && h.end === hint.end) {
      return { ...h, original: h.replacement, replacement: h.original, end: h.start + size };
    }
    return h.start >= hint.end ? { ...h, start: h.start + delta, end: h.end + delta } : h;
  });
  return {
    ...updated,
    ocr_speaker: result.ocr_speaker,
    ocr_speaker_original: result.ocr_speaker_original,
    ocr_speaker_suggestion: result.ocr_speaker_suggestion,
    ocr_speaker_candidate: result.ocr_speaker_candidate,
    soft_hints,
  };
}
