"""Сравнение расшифровки встречи со сценарием: WER и верность подписи говорящих.

    python tools/score.py data/meetings/<id>/meeting.json truth.json

truth.json пишет tools/fake_meeting.py --truth. Реплики сопоставляются по времени:
у каждой реплики сценария берутся куски расшифровки, которые на неё приходятся.
"""

from __future__ import annotations

import json
import re
import sys


def norm(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s-]", " ", text)
    return text.replace("-", " ").split()


def edits(a: list[str], b: list[str]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def main() -> None:
    meeting = json.load(open(sys.argv[1], encoding="utf-8"))
    truth = json.load(open(sys.argv[2], encoding="utf-8"))
    segs = sorted(meeting["transcript"], key=lambda s: s["start"])
    # Сценарий отсчитывает время от первой реплики, бот — от своего входа: выравниваем.
    shift = segs[0]["start"] - truth[0]["start"] if segs else 0.0
    def overlap(s, t):
        return min(s["end"], t["end"] + shift) - max(s["start"], t["start"] + shift)

    assigned: dict[int, list[dict]] = {i: [] for i in range(len(truth))}
    right_speaker = 0
    for s in segs:
        i = max(range(len(truth)), key=lambda k: overlap(s, truth[k]))
        assigned[i].append(s)
        right_speaker += s["speaker"] == truth[i]["speaker"]
    total = len(segs)
    ref_words = err = 0
    for i, t in enumerate(truth):
        hyp = norm(" ".join(s["text"] for s in assigned[i]))
        ref = norm(t["text"])
        e = edits(ref, hyp)
        ref_words += len(ref)
        err += e
        if e:
            print(f"[{t['speaker']}] {e} ош.: {' '.join(hyp)}")
    print(f"\nWER {100 * err / max(1, ref_words):.1f}% ({err} ошибок на {ref_words} слов)")
    print(f"Говорящий указан верно: {right_speaker} из {total}")


if __name__ == "__main__":
    main()
