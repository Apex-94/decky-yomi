import type { EngineStatus } from "./types";

export type FailureKind = "missing_engine" | "empty_text" | "ocr_failed" | "capture_failed";

export function classifyAnalysisError(
  error?: string | null,
  engineStatus?: EngineStatus | null
): FailureKind {
  const msg = (error || "").toLowerCase();
  if (msg.includes("no text detected")) {
    return "empty_text";
  }
  if (
    msg.includes("ocr engine not loaded") ||
    msg.includes("dictionary not loaded") ||
    msg.includes("not available") ||
    (engineStatus != null &&
      !engineStatus.loading &&
      (!engineStatus.ocr || !engineStatus.dictionary) &&
      !msg.includes("worker stopped") &&
      !msg.includes("capture") &&
      !msg.includes("ocr failed") &&
      !msg.includes("screenshot"))
  ) {
    return "missing_engine";
  }
  if (msg.includes("ocr failed") || msg.includes("worker stopped")) {
    return "ocr_failed";
  }
  return "capture_failed";
}
