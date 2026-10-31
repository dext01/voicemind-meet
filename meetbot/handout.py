"""Self-contained meeting handout. No scripts, remote assets, credentials or audio."""
from html import escape
from .export import _when
from .notes import _mmss


def to_html(meeting: dict, *, transcript: bool = False) -> str:
    e = lambda value: escape(str(value or ""), quote=True)
    n = meeting.get("notes") or {}
    blocks = []
    def section(title, content):
        if content: blocks.append(f"<section><h2>{title}</h2>{content}</section>")
    def items(values):
        return '<ul>' + ''.join(f'<li>{e(v)}</li>' for v in values) + '</ul>' if values else ''
    section('Кратко', f'<p class="summary">{e(n["summary"])}</p>' if n.get('summary') else '')
    section('Решения', items(n.get('decisions')))
    tasks = []
    for a in n.get('action_items', []):
        tasks.append(f'<article class="task"><h3>{"✓ " if a.get("done") else ""}{e(a.get("task"))}</h3>'
                     f'<p class="meta">{e(a.get("owner") or "Ответственный не указан")} · {e(a.get("due") or "Срок не указан")}</p>'
                     + (f'<blockquote>{e(a["quote"])}</blockquote>' if a.get('quote') else '') + '</article>')
    section('Следующие шаги', ''.join(tasks))
    section('Что обсуждали', ''.join(f'<h3>{e(t.get("title"))}</h3>{items(t.get("points"))}' for t in n.get('topics', [])))
    section('Открытые вопросы', items(n.get('open_questions')))
    if transcript:
        section('Расшифровка', ''.join(f'<article class="utterance"><h3>{e(s.get("speaker"))} <span class="meta">{_mmss(s.get("start", 0))}</span></h3><p>{e(s.get("text"))}</p></article>' for s in meeting.get('transcript', [])))
    status = 'Проверено человеком' if n.get('review_status') == 'approved' else 'Черновик · требуется проверка'
    warning = '<p class="warning">Запись неполная. В протоколе могут отсутствовать важные детали.</p>' if meeting.get('incomplete') else ''
    return f'''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer"><title>{e(meeting['title'])} — VoiceMind Meet</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f7f5f0;color:#262821;font:16px/1.65 system-ui,-apple-system,sans-serif}}
main{{max-width:900px;margin:40px auto;padding:48px;background:white;border:1px solid #e4e2d9;border-radius:24px}}
.brand,.meta,footer{{color:#676c61;font-size:13px}}.brand{{letter-spacing:.14em;text-transform:uppercase}}
h1{{font-size:clamp(28px,5vw,44px);line-height:1.15;margin:24px 0 16px}}h2{{font-size:23px;margin:0 0 18px}}h3{{font-size:17px;margin:0}}
p,li,h1,h3{{overflow-wrap:anywhere}}p{{white-space:pre-wrap}}section{{border-top:1px solid #e4e2d9;margin-top:32px;padding-top:28px}}
.summary{{font-size:18px}}.badge{{display:inline-block;background:#f4eedf;border-radius:30px;padding:5px 14px;font-size:13px}}
.task{{padding:18px 22px;background:#f8f8f3;border-radius:14px;margin:12px 0}}.task p{{margin:8px 0}}
blockquote{{border-left:3px solid #b1a270;margin:12px 0 0;padding-left:14px;color:#62675c;font-size:14px;white-space:pre-wrap}}
.warning{{background:#fff0d6;padding:16px;border-radius:12px}}li{{margin:8px 0}}footer{{margin-top:40px;border-top:1px solid #e4e2d9;padding-top:20px}}
@media(max-width:600px){{main{{margin:0;padding:24px;border:0;border-radius:0}}.task{{padding:16px}}}}
@media print{{body{{background:white}}main{{margin:0;padding:0;border:0}}.task{{break-inside:avoid}}h2,h3{{break-after:avoid}}}}
</style></head><body><main><header><div class="brand">VoiceMind Meet · протокол встречи</div>
<h1>{e(meeting['title'])}</h1><p class="meta">{e(_when(meeting))}</p>
<p class="meta">Участники: {e(', '.join(p['name'] for p in meeting.get('participants', [])))}</p>
<span class="badge">{status}</span>{warning}</header>{''.join(blocks)}
<footer>Снимок на момент скачивания. Последующие правки в VoiceMind сюда не попадут.
{'Включена расшифровка.' if transcript else 'Без полной расшифровки.'} Аудио и доступ к рабочему пространству в файл не включены.
Сверяйте важные решения с записью. Передавайте файл только нужным получателям.</footer>
</main></body></html>'''
