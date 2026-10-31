"""Экспорт протокола и расшифровки в Markdown и Word."""

from __future__ import annotations

import datetime as dt
import io

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .notes import _mmss, _ru_date


def _when(m: dict) -> str:
    ts = m.get("started_at") or m.get("created_at")
    d = dt.datetime.fromtimestamp(ts)
    dur = int(m.get("duration") or 0) // 60
    duration = f"{dur} мин" if dur else "меньше минуты"
    return f"{_ru_date(d).capitalize()}, {d:%H:%M} · {duration}"


def _speakers(m: dict) -> list[str]:
    return [p["name"] for p in m.get("participants", [])]


def _merged(m: dict) -> list[tuple[float, str, str]]:
    out: list[tuple[float, str, str]] = []
    for s in m.get("transcript", []):
        if out and out[-1][1] == s["speaker"] and s["start"] - out[-1][0] < 60:
            t, who, text = out[-1]
            out[-1] = (t, who, text + " " + s["text"])
        else:
            out.append((s["start"], s["speaker"], s["text"]))
    return out


def _md_cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", "<br>")


def to_markdown(m: dict) -> str:
    n = m.get("notes") or {}
    lines = [f"# {m['title']}", "", f"*{_when(m)}*  ", f"**Участники:** {', '.join(_speakers(m))}", ""]
    if n:
        lines += ["> Статус: " + ("проверено человеком" if n.get("review_status") == "approved" else "черновик, требуется проверка"), ""]
    if m.get("incomplete"):
        lines += ["> ⚠ Расшифровка неполная: часть реплик не обработана. Сверьте протокол с аудио.", ""]
    if n:
        if n.get("summary"):
            lines += ["## Кратко", "", n["summary"], ""]
        if n.get("decisions"):
            lines += ["## Решения", ""] + [f"- {d}" for d in n["decisions"]] + [""]
        if n.get("action_items"):
            lines += ["## Задачи", "", "| Задача | Ответственный | Срок |", "|---|---|---|"]
            lines += [f"| {'✓ ' if a.get('done') else ''}{_md_cell(a['task'])} | {_md_cell(a['owner'] or '—')} | {_md_cell(a['due'] or '—')} |" for a in n["action_items"]]
            lines.append("")
        if n.get("topics"):
            lines += ["## Что обсуждали", ""]
            for t in n["topics"]:
                lines += [f"### {t['title']}", ""] + [f"- {p}" for p in t["points"]] + [""]
        if n.get("open_questions"):
            lines += ["## Открытые вопросы", ""] + [f"- {q}" for q in n["open_questions"]] + [""]
    lines += ["## Расшифровка", ""]
    for t, who, text in _merged(m):
        lines += [f"**{who}** · {_mmss(t)}  ", text, ""]
    lines += ["---", "_Протокол составлен VoiceMind Meet автоматически. Сверяйте важное с расшифровкой._", ""]
    return "\n".join(lines)


ACCENT = RGBColor(0xB0, 0x7A, 0x12)
MUTED = RGBColor(0x6B, 0x66, 0x5C)


def _shade(cell, hex_fill: str) -> None:
    tc = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tc.append(shd)


def _borders(table, color: str = "D9D2C3") -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def _bullet(doc, text: str):
    p = doc.add_paragraph(text, style="List Bullet")
    p.paragraph_format.space_after = Pt(3)
    return p


def to_docx(m: dict) -> bytes:
    n = m.get("notes") or {}
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(11)
    for name, size in (("Title", 24), ("Heading 1", 15), ("Heading 2", 12.5)):
        s = doc.styles[name]
        s.font.name = "Calibri"
        s.font.size = Pt(size)
        s.font.color.rgb = RGBColor(0x1E, 0x1B, 0x16)

    doc.add_paragraph(m["title"], style="Title")
    p = doc.add_paragraph()
    r = p.add_run(_when(m))
    r.font.color.rgb = MUTED
    p = doc.add_paragraph()
    p.add_run("Участники: ").bold = True
    p.add_run(", ".join(_speakers(m)))

    if n:
        doc.add_paragraph("Статус: " + ("проверено человеком" if n.get("review_status") == "approved" else "черновик, требуется проверка"))
    if m.get("incomplete"):
        doc.add_paragraph("⚠ Расшифровка неполная: часть реплик не обработана. Сверьте протокол с аудио.")
    if n.get("summary"):
        doc.add_heading("Кратко", level=1)
        doc.add_paragraph(n["summary"])
    if n.get("decisions"):
        doc.add_heading("Решения", level=1)
        for d in n["decisions"]:
            _bullet(doc, d)
    if n.get("action_items"):
        doc.add_heading("Задачи", level=1)
        table = doc.add_table(rows=1, cols=3)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        _borders(table)
        widths = (Cm(9.5), Cm(3.6), Cm(3.9))
        for cell, title in zip(table.rows[0].cells, ("Задача", "Ответственный", "Срок")):
            cell.text = ""
            run = cell.paragraphs[0].add_run(title)
            run.bold = True
            _shade(cell, "F3E7C9")
        for a in n["action_items"]:
            row = table.add_row().cells
            row[0].text = ("✓ " if a.get("done") else "") + a["task"]
            row[1].text = a["owner"] or "—"
            row[2].text = a["due"] or "—"
        for row in table.rows:
            for cell, w in zip(row.cells, widths):
                cell.width = w
                for par in cell.paragraphs:
                    par.paragraph_format.space_after = Pt(2)
    if n.get("topics"):
        doc.add_heading("Что обсуждали", level=1)
        for t in n["topics"]:
            doc.add_heading(t["title"], level=2)
            for pt in t["points"]:
                _bullet(doc, pt)
    if n.get("open_questions"):
        doc.add_heading("Открытые вопросы", level=1)
        for q in n["open_questions"]:
            _bullet(doc, q)

    doc.add_page_break()
    doc.add_heading("Расшифровка", level=1)
    for t, who, text in _merged(m):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(who)
        r.bold = True
        r.font.color.rgb = ACCENT
        r = p.add_run(f"  {_mmss(t)}")
        r.font.color.rgb = MUTED
        r.font.size = Pt(9)
        doc.add_paragraph(text).paragraph_format.space_after = Pt(8)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("Протокол составлен VoiceMind Meet автоматически. Сверяйте важное с расшифровкой.")
    r.italic = True
    r.font.size = Pt(9)
    r.font.color.rgb = MUTED
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
