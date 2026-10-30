"""HTTP/WS API интерфейса: без моделей и браузера, встречи — настоящие Meeting из данных."""

import base64
import dataclasses
import json
import wave
from contextlib import asynccontextmanager

import numpy as np
import pytest
from fastapi.testclient import TestClient

from meetbot import meeting as meeting_mod
from meetbot import server, config, security
from meetbot.meeting import Meeting


class FakeAsr:
    async def health(self):
        return True

    def pending(self):
        return 0


class FakeNotes:
    async def health(self):
        return False


NOTES = {"title": "Планёрка", "summary": "Обсудили пилот.", "decisions": ["Запускаем в понедельник"],
         "action_items": [{"task": "Подготовить отчёт", "owner": "Анна", "due": "до пятницы"},
                          {"task": "Обновить сайт", "owner": "", "due": ""}],
         "topics": [{"title": "Пилот", "points": ["Сроки"]}], "open_questions": ["Кто отвечает?"],
         "generated_in": 12.3, "based_on_segments": 3}


def _data(mid: str) -> dict:
    return {
        "id": mid, "url": "https://meet.example.ru/planerka", "user_title": "", "glossary": "Gemma",
        "created_at": 1_760_000_000.0, "started_at": 1_760_000_005.0, "ended_at": 1_760_000_600.0,
        "status": "done",
        "participants": [{"id": "anna", "name": "Анна", "color": 0, "talk_time": 6.0},
                         {"id": "igor", "name": "Игорь", "color": 1, "talk_time": 2.0}],
        "transcript": [{"id": 1, "speaker_id": "anna", "speaker": "Анна", "start": 1.0, "end": 3.0, "text": "Привет всем."},
                       {"id": 2, "speaker_id": "igor", "speaker": "Игорь", "start": 3.5, "end": 5.5, "text": "Начнём с пилота."},
                       {"id": 3, "speaker_id": "anna", "speaker": "Анна", "start": 6.0, "end": 9.0, "text": "Отчёт будет к пятнице."}],
        "chat": [], "notes": json.loads(json.dumps(NOTES)), "seq": 3,
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = dataclasses.replace(server.settings, data_dir=tmp_path, password="", allowed_hosts=("meet.example.ru",))
    monkeypatch.setattr(config, "settings", cfg)
    security._create_limit._hits.clear()
    monkeypatch.setattr(server, "settings", cfg)
    monkeypatch.setattr(meeting_mod, "settings", cfg)

    @asynccontextmanager
    async def no_lifespan(_app):
        yield

    monkeypatch.setattr(server.app.router, "lifespan_context", no_lifespan)
    monkeypatch.setattr(server.S, "asr", FakeAsr(), raising=False)
    monkeypatch.setattr(server.S, "notes", FakeNotes(), raising=False)
    monkeypatch.setattr(server.S, "browsers", None, raising=False)
    monkeypatch.setattr(server.S, "meetings", {})
    m = Meeting("m1", "https://meet.example.ru/planerka", "", "Gemma", asr=None, notes=None, browsers=None, data=_data("m1"))
    server.S.meetings["m1"] = m
    audio = m.dir / "audio"
    audio.mkdir(parents=True)
    pcm = (np.sin(np.arange(16000 * 2) / 8) * 8000).astype("<i2")
    with wave.open(str(audio / "anna.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(pcm.tobytes())
    with TestClient(server.app) as c:
        yield c, m, cfg, monkeypatch


def test_health_reports_features(env):
    c, *_ = env
    h = c.get("/api/health").json()
    assert h["whisper"] is True and h["llm"] is False
    assert {"audio", "segment_edit", "notes_edit", "task_done", "retry_asr"} <= set(h["features"])
    assert "pdf" not in h["features"]


def test_list_search_and_status_filter(env):
    c, *_ = env
    assert [m["id"] for m in c.get("/api/meetings").json()] == ["m1"]
    hit = c.get("/api/meetings", params={"q": "пятнице"}).json()
    assert hit[0]["match"]["where"] == "text" and "пятнице" in hit[0]["match"]["text"]
    assert hit[0]["match"]["start"] == 6.0
    assert c.get("/api/meetings", params={"q": "игорь"}).json()[0]["match"]["where"] == "participant"
    assert c.get("/api/meetings", params={"q": "нет такого"}).json() == []
    assert c.get("/api/meetings", params={"status": "live,error"}).json() == []
    assert c.get("/api/meetings").json()[0]["excerpt"] == "Обсудили пилот."


def test_title_edit_and_reset(env):
    c, m, *_ = env
    r = c.patch("/api/meetings/m1", json={"title": "  Пилот   СибСенсор "})
    assert r.json()["title"] == "Пилот СибСенсор"
    assert c.get("/api/meetings/m1").json()["title"] == "Пилот СибСенсор"
    assert c.patch("/api/meetings/m1", json={"title": ""}).json()["title"] == "Планёрка"   # из протокола
    assert c.patch("/api/meetings/m1", json={"title": "x" * 121}).status_code == 422


def test_segment_edit_broadcasts(env):
    c, m, *_ = env
    with c.websocket_connect("/api/meetings/m1/ws") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        r = c.put("/api/meetings/m1/segments/2", json={"text": "Начнём с пилота СибСенсор."})
        assert r.status_code == 200 and r.json()["edited"] is True
        ev = ws.receive_json()
        assert ev["type"] == "segment_update" and ev["segment"]["text"] == "Начнём с пилота СибСенсор."
    seg = next(s for s in m.segments if s["id"] == 2)
    assert seg["asr_text"] == "Начнём с пилота."
    assert c.put("/api/meetings/m1/segments/99", json={"text": "x"}).status_code == 404
    assert c.put("/api/meetings/m1/segments/2", json={"text": "   "}).status_code == 400
    m.save()
    saved = json.loads((m.dir / "meeting.json").read_text())
    assert next(s for s in saved["transcript"] if s["id"] == 2)["text"] == "Начнём с пилота СибСенсор."


def test_notes_put_keeps_service_fields_and_checks_version(env):
    c, m, *_ = env
    ver = c.get("/api/meetings/m1").json()["notes_version"]
    body = {"summary": " Новое резюме ", "decisions": ["Да", " ", "Нет"],
            "action_items": [{"task": "Обновить сайт", "owner": "Игорь", "due": "завтра"}, {"task": "  "}],
            "topics": [], "open_questions": [], "base_version": ver}
    r = c.put("/api/meetings/m1/notes", json=body)
    assert r.status_code == 200
    n = r.json()["notes"]
    assert n["summary"] == "Новое резюме" and n["decisions"] == ["Да", "Нет"]
    assert n["action_items"] == [{"task": "Обновить сайт", "owner": "Игорь", "due": "завтра", "done": False}]
    assert n["edited"] is True and n["title"] == "Планёрка" and n["based_on_segments"] == 3
    # Старый отпечаток — значит, кто-то уже поменял протокол.
    assert c.put("/api/meetings/m1/notes", json=body).status_code == 409
    m.notes_status = "working"
    assert c.put("/api/meetings/m1/notes", json={**body, "base_version": ""}).status_code == 409


def test_task_done(env):
    c, m, *_ = env
    assert c.patch("/api/meetings/m1/notes/tasks/1", json={"done": True, "task": "Обновить сайт"}).status_code == 200
    assert m.notes["action_items"][1]["done"] is True
    assert c.patch("/api/meetings/m1/notes/tasks/1", json={"done": True, "task": "Другое"}).status_code == 409
    assert c.patch("/api/meetings/m1/notes/tasks/7", json={"done": True}).status_code == 404


def test_audio_full_and_ranges(env):
    c, m, *_ = env
    size = (m.dir / "audio" / "anna.wav").stat().st_size
    r = c.get("/api/meetings/m1/audio/anna")
    assert r.status_code == 200 and r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-type"] == "audio/wav" and len(r.content) == size
    r = c.get("/api/meetings/m1/audio/anna", headers={"Range": "bytes=0-1"})
    assert r.status_code == 206 and r.content == b"RI" and r.headers["content-range"] == f"bytes 0-1/{size}"
    r = c.get("/api/meetings/m1/audio/anna", headers={"Range": "bytes=40-49"})
    assert r.status_code == 206 and len(r.content) == 10
    assert int.from_bytes(r.content[:4], "little") == size - 44          # размер data из заголовка
    r = c.get("/api/meetings/m1/audio/anna", headers={"Range": "bytes=-100"})
    assert r.status_code == 206 and len(r.content) == 100
    r = c.get("/api/meetings/m1/audio/anna", headers={"Range": f"bytes={size}-"})
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{size}"
    assert c.get("/api/meetings/m1/audio/igor").status_code == 404          # участник есть, записи нет
    assert c.get("/api/meetings/m1/audio/..%2Fmeeting").status_code == 404


def test_audio_of_growing_file_gets_real_sizes(env):
    """Во время встречи wave ещё не дописал размеры в заголовок."""
    c, m, *_ = env
    path = m.dir / "audio" / "igor.wav"
    w = wave.open(str(path), "wb")
    w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
    w.writeframesraw(b"\x01\x00" * 1000)      # заголовок пишется по первому куску
    w.writeframesraw(b"\x02\x00" * 3000)
    w._file.flush()
    try:
        raw = path.read_bytes()
        assert int.from_bytes(raw[40:44], "little") == 2000
        r = c.get("/api/meetings/m1/audio/igor")
        assert len(r.content) == len(raw) and int.from_bytes(r.content[40:44], "little") == 8000
        assert int.from_bytes(r.content[4:8], "little") == len(raw) - 8
    finally:
        w.close()


def test_create_accepts_password(env, monkeypatch):
    c, *_ = env

    async def fake_start(self):
        pass

    monkeypatch.setattr(Meeting, "start", fake_start)
    r = c.post("/api/meetings", json={"url": "meet.example.ru/new-room", "password": "p"})
    assert r.status_code == 200 and r.json()["url"] == "https://meet.example.ru/new-room"
    assert c.post("/api/meetings", json={"url": "https://meet.example.ru/"}).status_code == 400


def test_delete_refuses_running(env):
    c, m, *_ = env
    m.status = "reconnecting"
    assert c.delete("/api/meetings/m1").status_code == 409
    m.status = "done"
    assert c.delete("/api/meetings/m1").status_code == 200
    assert not m.dir.exists() and c.get("/api/meetings/m1").status_code == 404


def test_password_protects_new_endpoints(env):
    c, m, cfg, monkeypatch = env
    monkeypatch.setattr(config, "settings", dataclasses.replace(cfg, password="pw"))
    assert c.get("/api/meetings/m1/audio/anna", headers={"Range": "bytes=0-1"}).status_code == 401
    assert c.put("/api/meetings/m1/segments/1", json={"text": "x"}).status_code == 401
    good = {"Authorization": "Basic " + base64.b64encode(b"any:pw").decode()}
    r = c.get("/api/meetings/m1/audio/anna", headers={**good, "Range": "bytes=0-1"})
    assert r.status_code == 206 and "vm_auth" in r.cookies
    c.cookies.clear()
    c.cookies.set("vm_auth", security.make_cookie())
    assert c.patch("/api/meetings/m1", json={"title": "С паролем"}).status_code == 200
    with pytest.raises(Exception):
        c.cookies.clear()
        with c.websocket_connect("/api/meetings/m1/ws") as ws:
            ws.receive_json()


def test_approve_requires_current_completed_review(env):
    c,m,*_=env
    m.notes['based_on_revision']=m.revision
    def approve(**extra):return c.post('/api/meetings/m1/approve',json={'base_version':m.notes_version(),**extra})
    m.status='live';assert approve().status_code==409
    m.status='done';m.revision+=1;assert approve().status_code==409
    m.notes['based_on_revision']=m.revision
    m.incidents=[{'reason':'disconnect'}]
    assert approve().status_code==409
    assert approve(acknowledge_incomplete=True).status_code==200
    assert m.notes['review_status']=='approved'
    assert 'проверено человеком' in c.get('/api/meetings/m1/export.md').text
    assert c.put('/api/meetings/m1/segments/1',json={'text':'Исправленная реплика'}).status_code==200
    assert m.notes['review_status']=='draft' and approve(acknowledge_incomplete=True).status_code==409


def test_backup_refuses_live_meeting_and_maintenance_is_503(env):
    c,m,*_=env
    m.status='live';assert c.post('/api/admin/backup').status_code==409
    server.S.maintenance=True
    try:
        assert c.patch('/api/meetings/m1',json={'title':'x'}).status_code==503
        assert c.get('/healthz').status_code==200
    finally:server.S.maintenance=False


def test_notes_edit_requires_version_even_if_blank(env):
    c,m,*_=env
    assert c.put('/api/meetings/m1/notes',json={'summary':'x'}).status_code==409


def test_edit_summary_preserves_task_proof_and_completion(env):
    c,m,*_=env
    body={'summary':'Проверили вручную','base_version':m.notes_version(),
          'action_items':[{'task':'Подготовить отчёт','owner':'Анна','due':'до пятницы','done':True,
                           'quote':'Отчёт будет к пятнице.','source_segment_ids':[3]}]}
    r=c.put('/api/meetings/m1/notes',json=body)
    assert r.status_code==200
    task=r.json()['notes']['action_items'][0]
    assert task['source_checked'] and task['done']
    assert task['source_segment_ids']==[3] and task['quote']=='Отчёт будет к пятнице.'


def test_rename_invalidates_approved_revision(env):
    c,m,*_=env
    m.notes['review_status']='approved';before=m.revision
    assert c.post('/api/meetings/m1/participants/anna',json={'name':'Анна Петрова'}).status_code==200
    assert m.revision==before+1 and m.notes['review_status']=='draft'
    assert m.notes['action_items'][0]['owner']=='Анна Петрова'
