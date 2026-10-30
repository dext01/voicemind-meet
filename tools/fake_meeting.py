"""Синтетическая встреча для проверки бота: участники-боты говорят по сценарию.

    python tools/fake_meeting.py https://meet.ffmuc.net/vm-test-123 [--script tools/scripts/planerka.txt]

Каждый участник — отдельный Chromium. Вместо микрофона страница получает поток
из AudioContext, в который по общему расписанию проигрываются реплики, озвученные
`say` (macOS). Сценарий: строки «Имя: текст», пустые строки и # игнорируются.
Ровные паузы между репликами и общее расписание позволяют потом сравнить
расшифровку бота с исходным текстом (tools/score.py).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent

# Голос у macOS для русского один — различаем людей темпом речи.
RATES = [178, 195, 165, 205, 185]

FAKE_MIC_JS = r"""
(() => {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const dest = ctx.createMediaStreamDestination();
  window.__fake = { ctx, dest };
  const orig = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  navigator.mediaDevices.getUserMedia = async (c) => {
    if (c && c.audio) {
      ctx.resume();
      const tracks = [dest.stream.getAudioTracks()[0].clone()];
      if (c.video) { try { const v = await orig({ video: c.video }); tracks.push(...v.getVideoTracks()); } catch (e) {} }
      return new MediaStream(tracks);
    }
    return orig(c);
  };
  // epochMs — когда (по часам компьютера) должна начаться реплика.
  window.__fakePlay = async (b64, epochMs) => {
    const bin = atob(b64); const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    const buf = await ctx.decodeAudioData(u8.buffer);
    const src = ctx.createBufferSource(); src.buffer = buf; src.connect(dest);
    const when = ctx.currentTime + Math.max(0, (epochMs - Date.now()) / 1000);
    src.start(when);
    return buf.duration;
  };
})();
"""


def parse_script(path: Path) -> list[tuple[str, str]]:
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#") or ":" not in raw:
            continue
        who, text = raw.split(":", 1)
        lines.append((who.strip(), text.strip()))
    return lines


def synth(text: str, rate: int, out: Path) -> float:
    subprocess.run(["say", "-v", "Milena", "-r", str(rate), "-o", str(out),
                    "--data-format=LEI16@24000", text], check=True)
    with wave.open(str(out)) as w:
        return w.getnframes() / w.getframerate()


def fake_url(url: str, name: str) -> str:
    cfg = {
        "config.prejoinConfig.enabled": "false",
        "config.prejoinPageEnabled": "false",
        "config.startWithAudioMuted": "false",
        "config.startWithVideoMuted": "true",
        "config.startAudioOnly": "true",
        "config.channelLastN": "0",
        "config.p2p.enabled": "false",
        "config.disableDeepLinking": "true",
        "config.disableInitialGUM": "false",
        "userInfo.displayName": f'"{name}"',
    }
    return url + "#" + "&".join(f"{k}={quote(v, safe='')}" for k, v in cfg.items())


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--script", default=str(HERE / "scripts" / "planerka.txt"))
    ap.add_argument("--gap", type=float, default=0.8, help="пауза между репликами, с")
    ap.add_argument("--wait", type=float, default=8.0, help="сколько ждать перед первой репликой, с")
    ap.add_argument("--truth", default="", help="куда сохранить эталон (JSON)")
    ap.add_argument("--stay", type=float, default=6.0, help="сколько сидеть после последней реплики, с")
    args = ap.parse_args()

    script = parse_script(Path(args.script))
    people = list(dict.fromkeys(who for who, _ in script))
    tmp = Path(tempfile.mkdtemp(prefix="vm-fake-"))
    print(f"Озвучиваю {len(script)} реплик ({len(people)} участника)…", file=sys.stderr)
    clips = []
    for i, (who, text) in enumerate(script):
        wav = tmp / f"{i:03d}.wav"
        dur = synth(text, RATES[people.index(who) % len(RATES)], wav)
        clips.append((who, text, wav, dur))

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=[
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--mute-audio"])
        pages = {}
        for who in people:
            ctx = await browser.new_context(permissions=["microphone"], locale="ru-RU")
            page = await ctx.new_page()
            await page.add_init_script(FAKE_MIC_JS)
            await page.goto(fake_url(args.url, who), wait_until="commit", timeout=30000)
            pages[who] = page
        for who, page in pages.items():
            for _ in range(180):
                ok = await page.evaluate("() => !!(window.APP && APP.conference && APP.conference._room"
                                         " && APP.conference._room.isJoined())")
                if ok:
                    break
                await asyncio.sleep(0.5)
            else:
                raise SystemExit(f"{who} не смог войти в комнату")
            # Свежие Jitsi не берут микрофон при входе без экрана «перед входом» —
            # включаем звук явно, это создаёт локальный трек из нашего AudioContext.
            await page.evaluate("async () => { await APP.conference.muteAudio(false); }")
            print(f"  {who} в комнате", file=sys.stderr)

        t0 = time.time() + args.wait
        t = t0
        truth = []
        for who, text, wav, dur in clips:
            b64 = base64.b64encode(wav.read_bytes()).decode()
            await pages[who].evaluate("([b, e]) => window.__fakePlay(b, e)", [b64, t * 1000])
            truth.append({"speaker": who, "text": text, "start": round(t - t0, 2), "end": round(t - t0 + dur, 2)})
            t += dur + args.gap
        total = t - time.time()
        print(f"Встреча идёт, ~{total:.0f} с…", file=sys.stderr)
        if args.truth:
            Path(args.truth).write_text(json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8")
        await asyncio.sleep(total + args.stay)
        for page in pages.values():
            try:
                await page.evaluate("() => APP.conference.hangup(false)")
            except Exception:
                pass
        await browser.close()
    print("Готово", file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
