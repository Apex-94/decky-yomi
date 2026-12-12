"""Bounded OCR evidence for automatic dialogue selection."""
from collections import deque
import re
import unicodedata

_NON_CONTENT_RE = re.compile(r"[\s\u3000「」『』（）()【】\[\]、。.,!！?？…・―ー―:;\"'~～]+")

def _fold_dakuten(text: str) -> str:
    """Normalize text for fuzzy OCR-to-hook matching by folding dakuten/handakuten.

    Decomposes kana via Unicode NFD and strips combining voiced/semi-voiced
    marks (U+3099, U+309A) along with punctuation/whitespace. This makes
    MeikiOCR's #1 error mode (`時間か無い` vs `時間が無い`) match at 1.00
    without ever affecting the exact hooked string returned to the user.
    """
    stripped = _NON_CONTENT_RE.sub("", text or "")
    decomposed = unicodedata.normalize("NFD", stripped)
    return "".join(ch for ch in decomposed if ch not in ("\u3099", "\u309a"))


def dakuten_folded_bigram_containment(ocr_text: str, candidate_text: str) -> float:
    """Return [0.0, 1.0] bigram containment between noisy OCR and a hook thread.

    Containment (`|A & B| / min(|A|, |B|)`) is preferred over Jaccard because
    OCR may miss a speaker nameplate or clip the end of a wrapped line while
    still matching the visible dialogue thread strongly (~0.85–0.98 vs <0.10
    for background/UI threads).
    """
    a = _fold_dakuten(ocr_text)
    b = _fold_dakuten(candidate_text)
    if not a or not b:
        return 0.0
    if len(a) < 2 or len(b) < 2:
        return 1.0 if (a in b or b in a) else 0.0
    bg_a = {a[i : i + 2] for i in range(len(a) - 1)}
    bg_b = {b[i : i + 2] for i in range(len(b) - 1)}
    denom = min(len(bg_a), len(bg_b))
    if denom == 0:
        return 0.0
    return len(bg_a & bg_b) / denom


def pairs(text):
    value = _fold_dakuten(text)
    return set(zip(value, value[1:]))


def dice(a, b):
    return 2 * len(a & b) / max(1, len(a) + len(b))


class Consensus:
    def __init__(self):
        self.frames = deque(maxlen=4)
        self.confirmed = self.probable = ""
        self.verified = 0
        self.offsets = {}

    @property
    def choice(self):
        return self.confirmed or self.probable

    @property
    def state(self):
        return "confirmed" if self.confirmed else "probable" if self.probable else "uncertain"

    def observe(self, text, candidates):
        # Bound memory even for pathological scene dumps.
        candidates = {key: value for key, value in candidates.items() if len(value) <= 512}
        screen = pairs(text[:1024])
        self.confirmed = self.probable = ""
        if not screen:
            return None
        frame = screen, {key: pairs(line) for key, line in candidates.items()}
        if self.frames and screen == self.frames[-1][0]:
            self.frames.pop()
        self.frames.append(frame)
        self.offsets = {}
        scores = []
        for key in candidates:
            evidence = {}
            previous_screen, previous_line = set(), set()
            early = late = 0
            for current, lines in self.frames:
                line = lines.get(key, set())
                similarity = dice(current, line)
                if len(current & line) >= 3:
                    change = dice(current - previous_screen, line - previous_line)
                    evidence[frozenset(current)] = 0.7 * similarity + 0.3 * change
                if dice(current, previous_line) >= max(0.65, similarity + 0.2):
                    early += 1
                if dice(previous_screen, line) >= max(0.65, similarity + 0.2):
                    late += 1
                previous_screen, previous_line = current, line
            if max(early, late) >= 2:
                self.offsets[key] = "early" if early >= late else "late"
            elif len(evidence) >= 2:
                scores.append((sum(evidence.values()) / len(evidence), key))
        scores.sort(reverse=True)
        if scores:
            best, key = scores[0]
            runner_up = scores[1][0] if len(scores) > 1 else 0
            if best >= 0.60 and best - runner_up >= 0.15:
                shared = len(screen & frame[1][key])
                if (dice(screen, frame[1][key]) >= 0.60 and shared >= 3
                        and shared >= len(frame[1][key]) * 0.65):
                    self.confirmed = key
                else:
                    return None
        if not self.confirmed and len(screen) >= 3:
            matches = [key for key, line in candidates.items()
                       if dakuten_folded_bigram_containment(text, line) >= 0.55]
            if len(matches) == 1 and matches[0] not in self.offsets:
                key = matches[0]
                if _fold_dakuten(text) == _fold_dakuten(candidates[key]):
                    self.probable = key
        if self.choice:
            self.verified += 1
        return self.choice or None
