"""Compare OCR thread selection from chronological, local JSONL observations.

Run from the repository with python3 scripts/replay_dialogue.py [recording.jsonl].
A frame has ms, screen (OCR), candidates (ID to text) and optional expected
(correct ID, or null for no visible dialogue). Events with reset=true start
a new session. No game process, screenshots or network connection are needed.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.dialogue import Consensus, dakuten_folded_bigram_containment
from backend.text_source import DialogueSource


def scenarios():
    lines = ["今日はもう帰りましょう。", "時間が無いんだから急いで！", "駅の前で待っているよ。", "次の電車は何時に来るの？"]
    ocr = [line.replace("が", "か") for line in lines[:3]]
    names = ["みさき", "さくら", "みさき"]
    menu = ["セーブ", "ロード", "ヘルプ"]
    preload = [a+b for a, b in zip(lines, lines[1:])]
    short = ["はい", "うん", "いや"]
    bodies = lines[:3]
    return [
        ("menu", ocr, dict(body=bodies, menu=menu), "body"),
        ("speaker", [n+"「"+t+"」" for n,t in zip(names, ocr)], dict(body=bodies, speaker=names), "body"),
        ("HUD", ["設定"+t for t in ocr], dict(body=bodies, hud=["設定"]*3), "body"),
        ("preload", ocr, dict(body=bodies, preload=preload), "body"),
        ("ahead", ocr, dict(ahead=lines[1:], menu=menu), None),
        ("initial tie", ocr, dict(body=bodies, rival=[lines[0], *menu[1:]]), "body"),
        ("short overlap", ocr, dict(short=["今", "時", "駅"], menu=menu), None),
        ("clipped", [line[:4] for line in ocr], dict(body=bodies, menu=menu), "body"),
        ("pause", [ocr[0]]*3, dict(body=[lines[0]]*3, menu=menu), "body"),
        ("short dialogue", short, dict(body=short, menu=menu), "body"),
        ("preload only", ocr, dict(preload=preload, menu=menu), None),
        ("stale", ocr, dict(stale=lines[:2]+[lines[1]], menu=menu), None),
    ]


def replay(events, reverse, totals):
    consensus, locked, last_ms, missed_at = Consensus(), None, -1, None
    timeline = DialogueSource(Path("."), "1")
    advance = 0
    for frame in events:
        event = frame.get("event", "frame")
        if frame.get("reset") or event in ("disconnect", "suspend", "reset", "rollback"):
            timeline.ingest("cleared", {}, 0)
            timeline.session = str(int(timeline.session or "0") + 1)
            consensus, locked, last_ms, missed_at = Consensus(), None, -1, None
            continue
        ms = frame["ms"]
        if ms < last_ms:
            raise ValueError("Expected chronological observations")
        last_ms = ms
        if event == "advance":
            advance += 1
            timeline.ingest("partial", {}, ms / 1000)
            continue
        if event in ("visible", "cleared", "partial"):
            timeline.ingest(event, frame, ms / 1000)
            continue
        screen, candidates = frame["screen"], frame["candidates"]
        if reverse:
            candidates = dict(reversed(list(candidates.items())))
        if not locked and len(candidates) >= 2:
            scores = {k: dakuten_folded_bigram_containment(screen, v) for k,v in candidates.items()}
            top = max(scores, key=scores.get)
            if scores[top] >= 0.55:
                locked = top
        choice = consensus.observe(screen, candidates)
        if choice:
            timeline.ingest("visible", {"text": candidates[choice], "utterance": str(advance)}, ms / 1000)
        else:
            timeline.ingest("cleared", {}, ms / 1000)
        if "expected" in frame:
            expected = frame["expected"]
            for name, selected in (("first lock", locked), ("consensus", choice)):
                counts = totals[name]
                counts["observations"] += 1
                counts["visible"] += int(expected is not None)
                if selected is None:
                    counts["abstentions"] += 1
                else:
                    counts["correct" if selected == expected else "wrong"] += 1
            if expected and choice != expected and missed_at is None:
                missed_at = ms
            elif expected and choice == expected and missed_at is not None:
                totals["consensus"]["recoveries"] += 1
                totals["consensus"]["recovery_ms_total"] += ms - missed_at
                missed_at = None
        if not reverse:
            print(ms, consensus.state, choice or "-", consensus.offsets)
    if not reverse:
        print("History entries", len(timeline.history))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", nargs="?", type=Path)
    args = parser.parse_args()
    totals = {"first lock": Counter(), "consensus": Counter()}
    if args.recording:
        sessions = [(args.recording.name, [json.loads(row) for row in
                     args.recording.read_text(encoding="utf-8").splitlines() if row.strip()])]
    else:
        sessions = []
        for name, screens, streams, expected in scenarios():
            events = [dict(ms=i*2000, screen=screen, candidates={k:v[i] for k,v in streams.items()})
                      for i,screen in enumerate(screens)]
            events[-1]["expected"] = expected
            sessions.append((name, events))
    for name, events in sessions:
        print(name)
        for reverse in (False, True):
            replay(events, reverse, totals)
    for counts in totals.values():
        counts["coverage"] = counts["correct"] / max(1, counts["visible"])
        counts.setdefault("wrong", 0)
    print(json.dumps(totals, indent=2))


if __name__ == "__main__":
    main()
