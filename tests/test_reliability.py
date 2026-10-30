import asyncio
import datetime as dt
import time
from types import SimpleNamespace

import numpy as np
import pytest

from meetbot.asr import AsrResult, Transcriber
from meetbot.bot import check_host, normalize_url, join_url
from meetbot.meeting import Meeting, _Track
from meetbot.notes import NotesWriter
from meetbot.vad import Utterance
import meetbot.server as server


def meeting(tmp_path, **kwargs):
    m = Meeting("audit", "https://meet.ffmuc.net/test", "", "", asr=None, notes=None, browsers=None, **kwargs)
    m.dir = tmp_path / "meeting"
    m.started_at = time.time()
    return m


def test_delete_cancels_pending_save_and_notes(tmp_path, monkeypatch):
    async def run():
        m = meeting(tmp_path)
        m.status = "done"
        m.save()
        m.save_soon(.01)
        cancelled = asyncio.Event()
        async def background():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                m.save_soon(.001)
        m._spawn(background())
        await asyncio.sleep(0)
        monkeypatch.setattr(server.S, "meetings", {m.id: m})
        await server.delete_meeting(m.id)
        await asyncio.sleep(.03)
        assert cancelled.is_set()
        assert not m.dir.exists()
        m.save()
        assert not m.dir.exists()
    asyncio.run(run())


def test_asr_error_is_distinct_from_silence():
    async def run():
        t = Transcriber("http://unused", "ru", 5)
        async def fail(*args):
            raise RuntimeError("offline")
        t.transcribe = fail
        got = []
        done = asyncio.Event()
        async def cb(result):
            got.append(result)
            done.set()
        t.start()
        t.submit("m:p", np.ones(16000, np.float32), "", True, cb)
        await asyncio.wait_for(done.wait(), 1)
        assert got[0].error and not got[0].text
        await t.close()
    asyncio.run(run())


@pytest.mark.parametrize("text", ["ага", "угу", "Ага.", "Угу!"])
def test_short_agreement_is_not_filtered(text):
    assert Transcriber._accept({"segments": [{"text": text, "avg_logprob": -.1, "no_speech_prob": 0}]}, 1) == text


def test_queue_rejects_overload_without_losing_accepted_audio(monkeypatch):
    async def run():
        monkeypatch.setattr("meetbot.asr.settings", SimpleNamespace(max_pending=1))
        t = Transcriber("http://unused", "ru", 5)
        async def cb(result): pass
        pcm = np.ones(16000, np.float32)
        assert t.submit("a", pcm, "", True, cb)
        assert not t.submit("b", pcm, "", True, cb)
        assert t.pending() == 1
        await t.close()
    asyncio.run(run())


def test_stop_waits_for_last_segment_before_notes(tmp_path):
    async def run():
        m = meeting(tmp_path)
        m.status = "live"
        m.pending = 1
        m._drained.clear()
        seen = []
        async def notes(): seen.extend(m.segments)
        m.make_notes = notes
        task = asyncio.create_task(m.stop())
        await asyncio.sleep(.01)
        assert not task.done() and m.status == "processing" and not seen
        m.add_segment("p", 0, 1, "Последняя реплика")
        m.pending = 0
        m._drained.set()
        await asyncio.wait_for(task, 1)
        assert seen[0]["text"] == "Последняя реплика"
        assert m.status == "done"
        await m.dispose()
    asyncio.run(run())


def test_failure_is_saved_and_exported(tmp_path, monkeypatch):
    from meetbot.export import to_markdown
    import meetbot.meeting as module
    async def run():
        monkeypatch.setattr(module, "SileroVad", lambda _: None)
        m = meeting(tmp_path)
        async def finish(job): pass
        callbacks = []
        def submit(*args): callbacks.append(args[-1]); return True
        m.asr = SimpleNamespace(submit=submit)
        tr = _Track(m, "p")
        tr._utterance(Utterance(start=0, end=1, pcm=np.ones(16000, np.float32), final=True))
        assert m.pending == 1
        await callbacks[0](AsrResult(error="offline"))
        assert m.pending == 0 and m._drained.is_set() and m.full()["incomplete"]
        assert "неполная" in to_markdown(m.full())
        m.save()
        import json
        assert json.loads((m.dir / "meeting.json").read_text())["failures"]
        await m.dispose()
    asyncio.run(run())


def test_jwt_and_host_allowlist():
    url = normalize_url("https://meet.company.ru/room?jwt=abc%2Bxyz#old")
    assert "jwt=abc%2Bxyz" in join_url(url, "Бот")
    check_host(url, ("meet.company.ru",))
    for bad in ("https://127.0.0.1/r", "https://meet.company.ru.evil.com/r", "https://user:pass@meet.company.ru/r"):
        with pytest.raises(ValueError): check_host(bad, ("meet.company.ru",))
    with pytest.raises(ValueError): normalize_url("https://user:pass@meet.company.ru/r")


def test_server_rejects_unapproved_host_and_active_limit(monkeypatch):
    from fastapi import HTTPException
    async def run():
        import dataclasses
        from meetbot import config
        from starlette.requests import Request
        cfg = dataclasses.replace(config.settings, allowed_hosts=("meet.company.ru",), max_meetings=1)
        monkeypatch.setattr(server, "settings", cfg)
        monkeypatch.setattr(config, "settings", cfg)
        monkeypatch.setattr(server.S, "meetings", {"x": SimpleNamespace(url="https://meet.company.ru/old", status="processing")})
        for url, code in (("https://localhost/admin", 400), ("https://meet.company.ru/new", 429)):
            with pytest.raises(HTTPException) as e:
                await server.create_meeting(server.NewMeeting(url=url), Request({"type":"http", "client":("127.0.0.1",1), "headers":[]}))
            assert e.value.status_code == code
    asyncio.run(run())


def test_long_monologue_chat_and_hierarchical_merge_are_bounded():
    async def run():
        w = NotesWriter("http://unused", 6000)
        calls = []
        async def tokens(text): return len(text)
        w._tokens = tokens
        async def ask(system, user, max_tokens=2500):
            assert len(system + user) <= 6000 - max_tokens - 512
            calls.append(system)
            return {"title": "Тест", "summary": "а" * 1200, "topics": [], "decisions": [], "action_items": [], "open_questions": []}
        w._ask = ask
        n = await w.write(title="Тест", date=dt.datetime(2026, 10, 30), participants=["А"], lines=["монолог " * 3000], chat=["чат " * 2000])
        assert n["title"] == "Тест" and len(calls) > 10
        await w.close()
    asyncio.run(run())


def test_browser_guards_all_http_and_websocket_destinations(monkeypatch):
    from meetbot.bot import JitsiBot
    import meetbot.config as config
    class Page:
        async def expose_function(self, *a): pass
        async def add_init_script(self, *a): pass
        def on(self, *a): pass
        async def goto(self, *a, **kw): raise RuntimeError("navigation boundary")
    class Context:
        async def new_page(self): return Page()
        async def route(self, pattern, handler): self.http = handler
        async def route_web_socket(self, pattern, handler): self.ws = handler
    class Browser:
        async def new_context(self, **kw):
            assert kw["permissions"] == [] and kw["service_workers"] == "block"
            return ctx
    class Browsers:
        async def browser(self): return Browser()
    class Route:
        def __init__(self, url, kind="image"):
            self.request = SimpleNamespace(url=url, resource_type=kind)
            self.allowed = self.blocked = False
        async def abort(self): self.blocked = True
        async def continue_(self): self.allowed = True
    class Socket:
        def __init__(self, url): self.url = url; self.allowed = self.blocked = False
        async def close(self, **kw): self.blocked = True
        def connect_to_server(self): self.allowed = True
    async def run():
        monkeypatch.setattr(config, "settings", SimpleNamespace(allowed_hosts=("meet.company.ru",), resource_hosts=("cdn.company.ru",)))
        bot = JitsiBot(Browsers(), "https://meet.company.ru/r", "Бот", "", lambda *a: None, lambda *a: None)
        with pytest.raises(RuntimeError, match="navigation boundary"): await bot.join(timeout=45)
        for url, kind, allowed in (("https://127.0.0.1/admin", "image", False),
                                   ("https://evil.example/redirect", "document", False),
                                   ("https://cdn.company.ru/lib.js", "script", True),
                                   ("https://meet.company.ru/config.js", "script", True)):
            r = Route(url, kind); await ctx.http(r)
            assert r.allowed == allowed and r.blocked != allowed
        for url, allowed in (("wss://meet.company.ru/xmpp", True), ("wss://127.0.0.1/ws", False)):
            ws = Socket(url); await ctx.ws(ws)
            assert ws.allowed == allowed and ws.blocked != allowed
    ctx = Context()
    asyncio.run(run())
