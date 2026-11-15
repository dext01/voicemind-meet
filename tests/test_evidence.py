import asyncio
import json

import httpx
import pytest

from meetbot.meeting import Meeting
from meetbot.notes import NotesWriter


def make_meeting():
    return Meeting('evidence', '', '', '', asr=None, notes=None, browsers=None, data={
        'status': 'done', 'participants': [],
        'transcript': [
            {'id': 1, 'speaker_id': 'a', 'start': 0, 'end': 1, 'text': 'Подготовлю'},
            {'id': 2, 'speaker_id': 'b', 'start': 2, 'end': 3, 'text': 'Нужно уточнить'},
            {'id': 3, 'speaker_id': 'a', 'start': 4, 'end': 5, 'text': 'отчёт завтра'},
        ],
    })


@pytest.mark.parametrize('ids,quote', [([1, 3], 'Подготовлю отчёт завтра'),
    ([3, 1], 'отчёт завтра Подготовлю'), ([3, 999], 'отчёт завтра'),
    ([True], 'Подготовлю'), ([{'id': 3}], 'отчёт завтра'), (None, 'отчёт завтра')])
def test_invalid_evidence_cannot_be_confirmed(ids, quote):
    m = make_meeting()
    notes = {'action_items': [{'quote': quote, 'source_segment_ids': ids}]}
    m.verify_sources(notes)
    assert notes['action_items'][0]['source_checked'] is False
    m.verify_sources(notes)
    assert notes['action_items'][0]['source_checked'] is False


def test_edit_rechecks_proof_and_reload_rechecks_legacy_flag(monkeypatch):
    m = make_meeting()
    m.notes = {'action_items': [{'quote': 'отчёт завтра', 'source_segment_ids': [3]}]}
    m.verify_sources(m.notes)
    assert m.notes['action_items'][0]['source_checked']
    monkeypatch.setattr(m, 'save_soon', lambda *args: None)
    m.edit_segment(3, 'отчёт отменён')
    assert not m.notes['action_items'][0]['source_checked']
    m.notes['action_items'][0]['source_checked'] = True
    m._load({'status': 'done', 'transcript': m.segments, 'notes': m.notes})
    assert not m.notes['action_items'][0]['source_checked']


def test_contiguous_same_speaker_quote_and_legacy_task():
    m = make_meeting()
    m.segments[1]['speaker_id'] = 'a'
    m.segments[1]['text'] = 'отчёт'
    notes = {'action_items': [
        {'quote': 'Подготовлю отчёт', 'source_segment_ids': [1, 2]},
        {'task': 'Старая задача', 'source_checked': True},
    ]}
    m.verify_sources(notes)
    assert notes['action_items'][0]['source_checked']
    assert not notes['action_items'][1]['source_checked']


@pytest.mark.parametrize('choice', [
    {'finish_reason': 'length', 'message': {'content': '{"title":"partial"}'}},
    {'message': {'content': '[]'}},
    {'message': {'content': None}},
])
def test_invalid_model_response_is_retried_and_fails(choice):
    async def run():
        writer = NotesWriter('http://llm', 8192)
        await writer._client.aclose()
        calls = []
        def handler(request):
            calls.append(json.loads(request.content)['cache_prompt'])
            return httpx.Response(200, json={'choices': [choice]})
        writer._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with pytest.raises((ValueError, TypeError)):
                await writer._ask('system', 'user')
            assert calls == [True, False]
        finally:
            await writer.close()
    asyncio.run(run())


@pytest.mark.parametrize('due', ['до пятницы', 'завтра', 'через две недели', '26 октября'])
def test_polish_preserves_spoken_deadline(due):
    import datetime as dt
    from meetbot.notes import polish
    notes = {'action_items': [{'task': 'Подготовить отчёт', 'owner': 'Анна', 'due': due}]}
    result = polish(notes, ['Анна'], dt.datetime(2026, 11, 15))
    assert result['action_items'][0]['due'] == due
