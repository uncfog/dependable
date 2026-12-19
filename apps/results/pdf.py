"""Report cards as a PDF: one A4 page per child, laid out like the paper card.

Like :mod:`apps.reports.pdf`, this file decides only where things go. Every figure
arrives worked out on a :class:`apps.results.cards.Card`; nothing here adds up a
mark or reads a model beyond the school's logo.
"""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from apps.core.branding import PRODUCT_NAME

from .cards import show_number

NAVY = colors.HexColor("#0f2547")
INK = colors.HexColor("#0f2547")
MUTED = colors.HexColor("#55657d")
LINE = colors.HexColor("#c9d3e2")
SOFT = colors.HexColor("#eef2f8")

PAGE = A4
MARGIN = 12 * mm
WIDTH = PAGE[0] - 2 * MARGIN


def _style(name, **kwargs) -> ParagraphStyle:
    base = {"fontName": "Helvetica", "fontSize": 8.5, "leading": 11, "textColor": INK}
    base.update(kwargs)
    return ParagraphStyle(name, **base)


SCHOOL = _style("school", fontName="Helvetica-Bold", fontSize=15, leading=18, alignment=TA_CENTER)
PLACE = _style("place", fontSize=8.5, leading=11, textColor=MUTED, alignment=TA_CENTER)
TITLE = _style("title", fontName="Helvetica-Bold", fontSize=10.5, leading=13, alignment=TA_CENTER)
CELL = _style("cell")
CELL_B = _style("cell-b", fontName="Helvetica-Bold")
CELL_C = _style("cell-c", alignment=TA_CENTER)
HEAD = _style("head", fontName="Helvetica-Bold", fontSize=7.5, leading=9.5,
              textColor=colors.white, alignment=TA_CENTER)
HEAD_L = _style("head-l", fontName="Helvetica-Bold", fontSize=7.5, leading=9.5,
                textColor=colors.white, alignment=0)
LABEL = _style("label", fontName="Helvetica-Bold", fontSize=8, leading=10.5, textColor=MUTED)
FOOT = _style("foot", fontSize=7, leading=9, textColor=MUTED)


def _p(text, style=CELL) -> Paragraph:
    from xml.sax.saxutils import escape

    return Paragraph(escape(str(text if text is not None else "")), style)


def _naira(amount) -> str:
    amount = Decimal(amount or 0)
    return f"N{amount:,.0f}" if amount == amount.to_integral_value() else f"N{amount:,.2f}"


def _logo(school):
    """The school's logo, if it is a picture ReportLab can draw (not an SVG)."""
    logo = getattr(school, "logo", None)
    if not logo or not getattr(logo, "name", ""):
        return None
    if logo.name.lower().endswith(".svg"):
        return None
    try:
        with logo.open("rb") as handle:
            data = BytesIO(handle.read())
        return Image(data, width=18 * mm, height=18 * mm, kind="proportional")
    except Exception:
        return None


def _grid(data, widths, *, head=True, extra=()):
    table = Table(data, colWidths=widths, repeatRows=1 if head else 0)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    if head:
        style.append(("BACKGROUND", (0, 0), (-1, 0), NAVY))
    table.setStyle(TableStyle(style + list(extra)))
    return table


def _header(sheet):
    school = sheet.klass.school
    place = ", ".join(p for p in (sheet.klass.branch.name if sheet.klass.branch else "",
                                  school.town) if p)
    text = [_p(school.name.upper(), SCHOOL)]
    if place:
        text.append(_p(place, PLACE))
    text.append(Spacer(1, 1.5 * mm))
    text.append(_p("REPORT SHEET", TITLE))
    logo = _logo(school)
    if logo is None:
        return text
    row = Table([[logo, text, ""]], colWidths=[22 * mm, WIDTH - 44 * mm, 22 * mm])
    row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return [row]


def _details(sheet, card, settings):
    result = sheet.result
    left = [
        ("Name of pupil", card.student.full_name.upper()),
        ("Session", f"{sheet.term.get_sequence_display()} {sheet.term.academic_year}"),
    ]
    if settings.show_attendance:
        present = card.report.days_present if card.report else None
        opened = result.days_opened if result else None
        if present is not None and opened:
            attendance = f"{present} out of {opened}"
        elif present is not None:
            attendance = str(present)
        else:
            attendance = "–"
        left.append(("Attendance", attendance))
    right = [("Class", sheet.klass.display_name)]
    if settings.show_position:
        right.append(("Position", card.position_label))
        right.append(("No. in class", str(card.class_size)))
    rows = []
    for i in range(max(len(left), len(right))):
        l_label, l_value = left[i] if i < len(left) else ("", "")
        r_label, r_value = right[i] if i < len(right) else ("", "")
        rows.append([_p(l_label, LABEL), _p(l_value, CELL_B), _p(r_label, LABEL), _p(r_value, CELL_B)])
    table = Table(rows, colWidths=[28 * mm, WIDTH / 2 - 28 * mm, 26 * mm, WIDTH / 2 - 26 * mm])
    table.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1.5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return table


def _subjects(table, start: int):
    columns = table.columns
    head = [_p("S/N", HEAD), _p("SUBJECTS", HEAD_L)]
    head += [_p(f"{c['label'].upper()} {c['max']}", HEAD) for c in columns]
    head += [_p(f"TOTAL {table.group.maximum}", HEAD), _p("REMARK", HEAD)]
    data = [head]
    for offset, line in enumerate(table.lines):
        data.append(
            [_p(start + offset, CELL_C), _p(line.subject.name.upper())]
            + [_p(m, CELL_C) for m in line.shown_marks]
            + [_p(line.shown_total, CELL_B), _p(line.remark.upper(), CELL_C)]
        )
    mark_w = 15 * mm
    fixed = 9 * mm + mark_w * (len(columns) + 1) + 26 * mm
    widths = [9 * mm, WIDTH - fixed] + [mark_w] * (len(columns) + 1) + [26 * mm]
    extra = [("ALIGN", (2, 1), (-1, -1), "CENTER")]
    return _grid(data, widths, extra=extra)


def _year(year):
    """The third term card's session table: each subject in each term, out of 100."""
    head = [_p("SUBJECTS", HEAD_L)]
    head += [_p(t.get_sequence_display().upper(), HEAD) for t in year.terms]
    head += [_p("AVERAGE", HEAD), _p("REMARK", HEAD)]
    data = [head]
    for row in year.subjects:
        data.append([_p(row.subject.name.upper())] + [_p(v, CELL_C) for v in row.shown]
                    + [_p(show_number(row.average), CELL_B), _p(row.remark.upper(), CELL_C)])
    data.append([_p("TERM AVERAGE", CELL_B)] + [_p(v, CELL_C) for v in year.shown_term_averages]
                + [_p(show_number(year.average) if year.average is not None else "–", CELL_B),
                   _p(year.remark.upper(), CELL_C)])
    mark_w = 22 * mm
    widths = [WIDTH - mark_w * (len(year.terms) + 1) - 26 * mm] + [mark_w] * (len(year.terms) + 1) + [26 * mm]
    return _grid(data, widths, extra=[("ALIGN", (1, 1), (-1, -1), "CENTER")])


def _ratings(title, names, ratings):
    data = [[_p(title, HEAD_L), _p("RATING", HEAD)]]
    for name in names:
        data.append([_p(name.upper()), _p((ratings or {}).get(name, "–"), CELL_C)])
    return _grid(data, [WIDTH / 2 - 22 * mm - 3 * mm, 22 * mm])


def _key(bands, settings):
    rows = [[_p("GRADE / REMARK", HEAD_L)]]
    previous = 100
    for band in bands:
        letter = f" ({band.letter})" if band.letter and settings.remark_style != "words" else ""
        rows.append([_p(f"{band.minimum} – {previous}   {band.remark.upper()}{letter}")])
        previous = band.minimum - 1
    return _grid(rows, [WIDTH / 2 - 3 * mm])


def _line(label, value):
    return Paragraph(
        f"<b>{label}:</b> {value}" if value else f"<b>{label}:</b> ________________________________",
        CELL,
    )


def _card(sheet, card, owed):
    settings = sheet.marking.settings
    from xml.sax.saxutils import escape

    yield from _header(sheet)
    yield Spacer(1, 3 * mm)
    yield _details(sheet, card, settings)
    yield Spacer(1, 2.5 * mm)
    start = 1
    for table in card.tables:
        yield _subjects(table, start)
        yield Spacer(1, 1.5 * mm)
        start += len(table.lines)
    if settings.show_marks_obtained:
        yield Paragraph(
            f"<b>MARKS OBTAINED:</b> {escape(show_number(card.obtained))} OUT OF {card.possible}"
            f"&nbsp;&nbsp;&nbsp;&nbsp;<b>AVERAGE:</b> {card.average}",
            CELL,
        )
        yield Spacer(1, 2 * mm)
    if card.year and card.year.subjects:
        yield Paragraph(f"<b>THE SESSION {escape(sheet.term.academic_year or '')} (MARKS OUT OF 100)</b>", CELL)
        yield Spacer(1, 1 * mm)
        yield _year(card.year)
        if settings.show_position:
            yield Spacer(1, 1 * mm)
            yield Paragraph(f"<b>POSITION FOR THE SESSION:</b> {card.year.position_label} OUT OF {card.year.class_size}", CELL)
        yield Spacer(1, 2 * mm)
    report = card.report
    if settings.show_class_teacher_comment:
        yield _line("CLASS TEACHER'S COMMENT", escape(report.class_teacher_comment.upper()) if report else "")
        yield Spacer(1, 2 * mm)

    ratings = report.ratings if report else {}
    left = _ratings("AFFECTIVE REPORT", settings.trait_list, ratings) if settings.trait_list else None
    right_parts = []
    if settings.skill_list:
        right_parts.append(_ratings("PSYCHOMOTOR REPORT", settings.skill_list, ratings))
        right_parts.append(Spacer(1, 2 * mm))
    right_parts.append(_key(sheet.marking.bands, settings))
    side = Table([[left or "", right_parts]], colWidths=[WIDTH / 2, WIDTH / 2])
    side.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    yield side
    yield Spacer(1, 3 * mm)

    title = (settings.head_title or "Head Teacher").upper()
    if settings.show_head_comment:
        yield _line(f"{escape(title)}'S COMMENT", escape(report.head_comment.upper()) if report and report.head_comment else "")
        yield Spacer(1, 1.5 * mm)
    if settings.show_counsellor_remark:
        yield _line("GUIDANCE AND COUNSELLOR'S REMARK",
                    escape(report.counsellor_remark.upper()) if report and report.counsellor_remark else "")
        yield Spacer(1, 1.5 * mm)
    if settings.show_fees:
        amount = owed.get(card.student.pk)
        yield _line("OUTSTANDING FEES", _naira(amount) if amount is not None else "")
        yield Spacer(1, 1.5 * mm)
    if settings.show_next_term:
        begins = sheet.result.next_term_begins if sheet.result else None
        yield _line("NEXT TERM BEGINS", begins.strftime("%d %B %Y").upper() if begins else "")
        yield Spacer(1, 1.5 * mm)
    yield _line(f"{escape(title)}'S SIGNATURE AND STAMP", "")


def render(sheet, chosen, *, owed=None) -> bytes:
    """``chosen`` cards from ``sheet``, one page each, as PDF bytes."""
    owed = owed or {}
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=PAGE, leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN, bottomMargin=MARGIN + 4 * mm,
        title=f"{sheet.klass.display_name} {sheet.term.name} results",
        author=sheet.klass.school.name, creator=PRODUCT_NAME,
    )
    story = []
    for index, card in enumerate(chosen):
        if index:
            story.append(PageBreak())
        story.extend(_card(sheet, card, owed))
    if not story:
        story.append(_p("No children in this class for this term."))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 6.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, 7 * mm, f"Issued with {PRODUCT_NAME}")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
