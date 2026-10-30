import datetime as dt
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from meetbot.asr import Transcriber, clean_text
from meetbot.bot import join_url, normalize_url
from meetbot.config import settings
from meetbot.notes import polish, resolve_due, transcript_lines
from meetbot.vad import SR, Segmenter, SegmenterConfig, SileroVad

TUESDAY = dt.date(2026, 10, 20)


@pytest.mark.parametrize("said, expected", [
    ("до пятницы", "до пятницы (пт, 23 окт)"),
    ("в среду", "в среду (ср, 21 окт)"),
    ("до вторника", "до вторника (дату уточнить)"),    # тот же день неоднозначен
    ("в следующий понедельник", "в следующий понедельник (пн, 26 окт)"),
    ("завтра", "завтра (ср, 21 окт)"),
    ("послезавтра", "послезавтра (чт, 22 окт)"),
    ("26 октября", "26 октября"),
    ("", ""),
    ("после пилота", "после пилота"),
])
def test_resolve_due(said, expected):
    assert resolve_due(said, TUESDAY) == expected


def test_normalize_url():
    assert normalize_url("meet.example.ru/planerka?x=1#frag") == "https://meet.example.ru/planerka?x=1"
    assert normalize_url(" https://meet.example.ru/team/room ") == "https://meet.example.ru/team/room"
    with pytest.raises(ValueError):
        normalize_url("https://meet.example.ru/")


def test_join_url_keeps_room_and_mutes_bot():
    u = join_url("https://meet.example.ru/room", "Бот")
    assert u.startswith("https://meet.example.ru/room#")
    assert "config.startWithAudioMuted=true" in u and "config.p2p.enabled=false" in u


def test_whisper_segments_are_glued_without_breaking_words():
    resp = {"segments": [
        {"text": " Запускаем пилот в понед", "avg_logprob": -0.1, "no_speech_prob": 0.0},
        {"text": "ельник, двадцать шестого .", "avg_logprob": -0.1, "no_speech_prob": 0.0},
    ]}
    assert Transcriber._accept(resp, 5.0) == "Запускаем пилот в понедельник, двадцать шестого."


def test_hallucinations_are_dropped():
    sub = {"segments": [{"text": " Субтитры сделал DimaTorzok", "avg_logprob": -0.3, "no_speech_prob": 0.2}]}
    assert Transcriber._accept(sub, 2.0) == ""
    real = {"segments": [{"text": " Спасибо за внимание к деталям в отчёте.", "avg_logprob": -0.1, "no_speech_prob": 0.0}]}
    assert Transcriber._accept(real, 3.0) == "Спасибо за внимание к деталям в отчёте."


def test_loops_are_trimmed():
    resp = {"segments": [{"text": " да, да, да, да, да, да хорошо", "avg_logprob": -0.2, "no_speech_prob": 0.0}]}
    assert Transcriber._accept(resp, 3.0) == "да, да, да, хорошо"


def test_clean_text():
    assert clean_text("  [музыка] Привет ,  мир !") == "Привет, мир!"


def test_polish_matches_owner_and_dedupes():
    n = polish({
        "title": "Встреча: Планёрка", "summary": "x",
        "topics": [{"title": "Т", "points": ["а", "а"]}],
        "decisions": ["решили", "Решили"],
        "action_items": [{"task": "сделать отчёт", "owner": "игоря", "due": "до пятницы"},
                         {"task": "", "owner": "", "due": ""}],
        "open_questions": [],
    }, ["Анна", "Игорь Петров"], dt.datetime(2026, 10, 20, 12))
    assert n["title"] == "Планёрка"
    assert n["decisions"] == ["Решили"]
    assert n["topics"][0]["points"] == ["А"]
    assert n["action_items"] == [{"task": "Сделать отчёт", "owner": "Игорь Петров", "due": "до пятницы (пт, 23 окт)"}]


def test_transcript_lines_merge_same_speaker():
    segs = [{"speaker_id": "a", "start": 0, "end": 2, "text": "Раз."},
            {"speaker_id": "a", "start": 2.5, "end": 4, "text": "Два."},
            {"speaker_id": "b", "start": 4.5, "end": 6, "text": "Три."}]
    assert transcript_lines(segs, {"a": "Анна", "b": "Игорь"}) == ["[00:00] Анна: Раз. Два.", "[00:04] Игорь: Три."]


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    """Две фразы с паузой 1,5 с между ними, голосом macOS (тест пропускается без `say`)."""
    out = tmp_path_factory.mktemp("vad") / "s.wav"
    try:
        subprocess.run(["say", "-v", "Milena", "-o", str(out), "--data-format=LEI16@16000",
                        "Первая фраза для проверки. [[slnc 1500]] Вторая фраза после паузы."], check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        pytest.skip("нет say")
    with wave.open(str(out)) as w:
        if w.getnframes() == 0:
            pytest.skip("системный TTS недоступен в этом окружении")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
    return np.concatenate([np.zeros(SR // 2, np.float32), pcm, np.zeros(SR, np.float32)])


@pytest.mark.skipif(not settings.vad_model.exists(), reason="нет модели VAD")
def test_segmenter_splits_on_pause_and_handles_chunking(speech):
    finals, partials, speaking = [], [], []
    seg = Segmenter(SileroVad(settings.vad_model), SegmenterConfig(partial_every=0.8),
                    on_utterance=lambda u: (finals if u.final else partials).append(u),
                    on_speech=speaking.append)
    # Куски по 100 мс, как от браузера, с неровной границей окна VAD.
    for i in range(0, len(speech), 1600):
        seg.feed(i / SR, speech[i:i + 1600])
    seg.flush()
    real = [u for u in finals if len(u.pcm)]
    assert len(real) == 2
    assert real[0].start == pytest.approx(0.5, abs=0.4)
    assert real[1].start > real[0].end + 0.8
    assert speaking == [True, False, True, False]
    assert partials, "должен быть промежуточный текст во время длинной фразы"


@pytest.mark.skipif(not settings.vad_model.exists(), reason="нет модели VAD")
def test_segmenter_closes_utterance_on_stream_gap(speech):
    finals = []
    seg = Segmenter(SileroVad(settings.vad_model), SegmenterConfig(),
                    on_utterance=lambda u: u.final and len(u.pcm) and finals.append(u))
    half = SR * 2
    seg.feed(0.0, speech[:half])
    seg.feed(10.0, speech[half:])          # участник пропал на 8 секунд
    seg.flush()
    assert finals and all(u.end <= 2.1 or u.start >= 10.0 for u in finals)


def test_placeholders_cleared_and_question_not_a_task():
    n = polish({
        "title": "", "summary": "", "topics": [], "decisions": [],
        "action_items": [
            {"task": "Отвечать пользователям в первый день пилота", "owner": "Не определен", "due": "Не указано"},
            {"task": "Отвечать пользователям в первый день", "owner": "Анна", "due": ""},
            {"task": "Обновить сайт", "owner": "не назначен", "due": "—"},
        ],
        "open_questions": ["Кто будет отвечать пользователям в первый день пилота?"],
    }, ["Анна"], dt.datetime(2026, 10, 20))
    assert n["action_items"] == [{"task": "Обновить сайт", "owner": "", "due": ""}]


def test_notes_retry_without_cache_after_timeout():
    import asyncio
    import json

    import httpx

    from meetbot.notes import NotesWriter

    calls = []

    def handler(req):
        calls.append(json.loads(req.content)["cache_prompt"])
        if len(calls) == 1:
            raise httpx.ReadTimeout("stuck", request=req)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"title": "ok"}'}}]})

    async def run():
        w = NotesWriter("http://llm", 32768)
        w._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return await w._ask("s", "u")

    assert asyncio.run(run()) == {"title": "ok"}
    assert calls == [True, False]
