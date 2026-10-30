"""Бот-участник Jitsi Meet: заходит по ссылке через Chromium и отдаёт звук участников."""

from __future__ import annotations

import asyncio
import base64
import math
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote, urlsplit, urlunsplit

import numpy as np
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from .vad import SR

log = logging.getLogger("meetbot.bot")

_CAPTURE_JS = (Path(__file__).parent / "capture.js").read_text(encoding="utf-8")

AudioSink = Callable[[str, float, np.ndarray], None]
EventSink = Callable[[dict], Awaitable[None] | None]


class JoinError(RuntimeError):
    pass


def normalize_url(url: str) -> str:
    """Принимает ссылку на комнату Jitsi в любом виде, возвращает https://host/room."""
    url = url.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    parts = urlsplit(url)
    room = parts.path.strip("/")
    if (not parts.hostname or not room or parts.username or parts.password
            or parts.scheme not in ("http", "https")):
        raise ValueError("Нужна ссылка на комнату, например https://meet.example.ru/planerka")
    try:
        parts.port
    except ValueError as e:
        raise ValueError("Неверный порт сервера") from e
    return urlunsplit(("https", parts.netloc, "/" + room, parts.query, ""))


def join_url(url: str, bot_name: str) -> str:
    cfg = {
        "config.prejoinConfig.enabled": "false",
        "config.prejoinPageEnabled": "false",
        "config.startWithAudioMuted": "true",
        "config.startWithVideoMuted": "true",
        "config.startAudioOnly": "true",
        # Видео боту не нужно: не тратим канал и процессор на его приём.
        "config.channelLastN": "0",
        # Через P2P Jitsi работает только вдвоём; с мостом поведение одно для всех.
        "config.p2p.enabled": "false",
        "config.disableDeepLinking": "true",
        "config.disableInitialGUM": "true",
        "config.enableNoisyMicDetection": "false",
        "config.disableAudioLevels": "false",
        "config.notifications": "[]",
        "interfaceConfig.SHOW_CHROME_EXTENSION_BANNER": "false",
        "userInfo.displayName": '"' + bot_name + '"',
    }
    frag = "&".join(f"{k}={quote(v, safe='')}" for k, v in cfg.items())
    return f"{normalize_url(url)}#{frag}"


def check_host(url: str, allowed_hosts: tuple[str, ...]) -> None:
    parts = urlsplit(url)
    authority = (parts.hostname or "").lower()
    if parts.port and parts.port != 443:
        authority += f":{parts.port}"
    if parts.scheme != "https" or parts.username or parts.password or authority not in allowed_hosts:
        raise ValueError("Сервер не разрешён. Добавьте доверенный Jitsi в VM_ALLOWED_HOSTS.")


class Browsers:
    """Один Chromium на процесс, у каждой встречи свой изолированный контекст."""

    def __init__(self, headless: bool = True):
        self.headless = headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def browser(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                if self._pw is None:
                    self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(
                    headless=self.headless,
                    args=[
                        "--use-fake-ui-for-media-stream",
                        "--use-fake-device-for-media-stream",
                        "--autoplay-policy=no-user-gesture-required",
                        "--disable-background-timer-throttling",
                        "--disable-renderer-backgrounding",
                        "--disable-backgrounding-occluded-windows",
                        "--mute-audio",
                    ],
                )
            return self._browser

    async def close(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()


class JitsiBot:
    def __init__(self, browsers: Browsers, url: str, bot_name: str, join_message: str,
                 on_audio: AudioSink, on_event: EventSink):
        self.browsers = browsers
        self.url = normalize_url(url)
        self.bot_name = bot_name
        self.join_message = join_message
        self.on_audio = on_audio
        self.on_event = on_event
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None
        self._frame0: int | None = None
        self._watch: asyncio.Task | None = None
        self.closed = asyncio.Event()
        self.room_password = ""
        self._intentional_leave = False
        self._audio_closed = False
        self._last_phase = ""

    # --- вызовы из страницы -------------------------------------------------

    def _audio(self, pid: str, frame: float, b64: str) -> None:
        if self._audio_closed or not isinstance(b64, str) or len(b64) > 16000: return
        if not isinstance(frame, (int, float)) or not math.isfinite(frame) or frame < 0: return
        try:
            raw = base64.b64decode(b64, validate=True)
            if len(raw) % 2 or len(raw) > SR: return
            pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        except (ValueError, TypeError): return
        if self._frame0 is None: self._frame0 = int(frame)
        self.on_audio(pid, (int(frame) - self._frame0) / SR, pcm)

    async def _event(self, ev: dict) -> None:
        if self._intentional_leave and ev.get("type") == "ended": return
        res = self.on_event(ev)
        if asyncio.iscoroutine(res):
            await res
        if ev.get("type") == "ended": self.closed.set()

    # --- жизненный цикл -----------------------------------------------------

    async def join(self, timeout: float | None = None) -> list[dict]:
        from .config import settings
        timeout = timeout or settings.join_timeout
        browser = await self.browsers.browser()
        self._ctx = await browser.new_context(permissions=[], service_workers="block",
                                              viewport={"width": 960, "height": 600},
                                              locale="ru-RU")
        page = self._page = await self._ctx.new_page()
        await page.expose_function("vmAudio", self._audio)
        await page.expose_function("vmEvent", self._event)
        await page.add_init_script(_CAPTURE_JS)
        def disconnected(*_args):
            if not self._intentional_leave:
                asyncio.create_task(self._event({"type": "ended", "reason": "connection"}))
        page.on("close", disconnected)
        page.on("crash", disconnected)

        from .config import settings
        check_host(self.url, settings.allowed_hosts)
        async def guard(route):
            try:
                check_host(route.request.url, settings.allowed_hosts if route.request.resource_type == "document"
                           else settings.allowed_hosts + settings.resource_hosts)
            except ValueError:
                await route.abort()
                return
            await route.continue_()
        async def guard_websocket(ws):
            try:
                check_host(ws.url.replace("wss://", "https://", 1), settings.allowed_hosts + settings.resource_hosts)
            except ValueError:
                await ws.close(code=1008, reason="Host not allowed")
                return
            ws.connect_to_server()
        await self._ctx.route("**/*", guard)
        await self._ctx.route_web_socket("**/*", guard_websocket)
        await page.goto(join_url(self.url, self.bot_name), wait_until="commit", timeout=min(timeout, 45) * 1000)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        prejoin_clicked = False
        while True:
            st = await page.evaluate("() => window.__vm && window.__vm.state()")
            if self._intentional_leave: raise JoinError("Подключение отменено")
            if st and st.get("joined"): break
            phase = await self._phase(page)
            if phase != self._last_phase:
                self._last_phase = phase
                await self._event({"type": "joining_phase", "phase": phase})
            if phase == "password" and self.room_password:
                await self._enter_password(page)
            if not prejoin_clicked:
                prejoin_clicked = await self._try_prejoin(page)
            if loop.time() > deadline:
                raise JoinError(await self._why_not_joined(page))
            await asyncio.sleep(0.5)

        res = await page.evaluate("(m) => window.__vm.start(m)", self.join_message)
        # Ноль шкалы времени — момент входа бота, а не первый пришедший звук.
        log.info("capture started: sample_rate=%s frame=%s", res.get("sample_rate"), res.get("frame"))
        if res.get("sample_rate", SR) != SR: raise JoinError("Браузер не поддержал частоту захвата 16 кГц")
        self._frame0 = int(res.get("frame") or 0)
        self._watch = asyncio.create_task(self._watchdog())
        return res.get("roster", [])

    async def _phase(self, page):
        text = (await page.locator("body").inner_text()).lower()
        if any(x in text for x in ("lobby", "лобби", "ask to join", "попросить войти")): return "lobby"
        if any(x in text for x in ("password required", "password to join", "password protected", "пароль конференции", "пароль встречи", "введите пароль")): return "password"
        if any(x in text for x in ("moderator", "модератор")): return "moderator"
        return "connecting"

    async def _enter_password(self, page):
        field = page.locator('input[type="password"]:visible')
        if await field.count():
            await field.first.fill(self.room_password)
            await field.first.press("Enter")
            await asyncio.sleep(1)

    async def _try_prejoin(self, page: Page) -> bool:
        """Если на сервере нельзя отключить экран «перед входом» из ссылки — проходим его сами."""
        try:
            name = page.locator("input#premeeting-name-input, input[name='name'], .prejoin-input-area input")
            if await name.count():
                await name.first.fill(self.bot_name)
                btn = page.locator("[data-testid='prejoin.joinMeeting'], .prejoin-preview-dropdown-btns ~ div, "
                                   "div[aria-label='Join meeting'], div[aria-label='Войти в конференцию']")
                if await btn.count():
                    await btn.first.click()
                else:
                    await name.first.press("Enter")
                return True
        except Exception:
            pass
        return False

    async def _why_not_joined(self, page: Page) -> str:
        try:
            text = (await page.evaluate("() => document.body.innerText")).lower()
        except Exception:
            text = ""
        if "пароль" in text or "password" in text:
            return "Не удалось войти: проверьте пароль комнаты."
        if "лобби" in text or "lobby" in text or "попросить войти" in text or "ask to join" in text:
            return "Бот ждёт в лобби: впустите «%s» в созвоне и запустите заново." % self.bot_name
        if "модератор" in text or "moderator" in text or "log in" in text or "войдите" in text:
            return "Сервер ждёт модератора: войдите в комнату первым, потом запускайте бота."
        return "Не удалось войти в комнату за отведённое время. Проверьте ссылку."

    async def _watchdog(self) -> None:
        """Страница могла молча отвалиться (сеть, перезагрузка) — замечаем это."""
        misses = 0
        stalled = 0
        previous_frame = None
        while not self.closed.is_set():
            await asyncio.sleep(3)
            try:
                st = await self._page.evaluate("async () => { if (!window.__vm) return null; await window.__vm.ensureRunning(); return window.__vm.state(); }")
                ok = bool(st and st.get("joined"))
                frame = st.get("frame") if st else None
                stalled = stalled + 1 if ok and st.get("tracks") and frame == previous_frame else 0
                previous_frame = frame
                if stalled >= 3:
                    await self._event({"type": "ended", "reason": "capture_stalled"})
                    return
            except Exception:
                ok = False
            misses = 0 if ok else misses + 1
            if misses >= 3:
                await self._event({"type": "ended", "reason": "connection"})
                return

    async def say(self, text: str) -> None:
        if self._page and not self._page.is_closed():
            try:
                await self._page.evaluate("(t) => window.__vm.say(t)", text)
            except Exception:
                pass

    async def leave(self) -> None:
        self._intentional_leave = True
        if self._watch and self._watch is not asyncio.current_task():
            self._watch.cancel()
            await asyncio.gather(self._watch, return_exceptions=True)
        if self._page and not self._page.is_closed():
            try:
                await asyncio.wait_for(self._page.evaluate("() => window.__vm.leave()"), 5)
            except Exception:
                pass
        self._audio_closed = True
        if self._ctx:
            try:
                await self._ctx.close()
            except Exception:
                pass
        self.closed.set()
