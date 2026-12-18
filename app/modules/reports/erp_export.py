"""Excel and PDF exports in the ERP reference layout.

Workbook: ``REPORT`` (title block, header row(s), every data row, grand total) and ``PARAMETERS & SUMMARY``
(the reference's parameter header + value row, then the summary counts and the report's counting rules).
PDF: the same rows and parameters; landscape A4/A3 by width, header rows repeated on every page, page x of y,
generation time. Both are built from the same ``rows`` list, so they always hold the same data.
"""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, A4, landscape, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.modules.reports.pdf import NumberedCanvas, ensure_fonts_registered
from app.modules.reports.schemas import ReportColumn

COMPANY = "MEDIATE HEALTHCARE"
HEADER_HEX = "1F3A8A"
TOTAL_HEX = "E0E7FF"
SUB_HEX = "DBEAFE"
GRID_HEX = "9CA3AF"


def _text(v: Any) -> str:
    return "" if v is None else str(v)


def _is_number(col: ReportColumn, v: Any) -> bool:
    return col.type == "number" and isinstance(v, (int, float)) and not isinstance(v, bool)


class ErpExport:
    def __init__(self, *, title: str, columns: list[ReportColumn], rows: list[dict[str, Any]],
                 sub_header: dict[str, str] | None, total: dict[str, Any] | None,
                 parameters: list[tuple[str, Any]], summary: dict[str, Any], notes: list[str],
                 generated_at: str, landscape_mode: bool) -> None:
        self.title = title
        self.columns = columns
        self.rows = rows
        self.sub_header = sub_header
        self.total = total
        self.parameters = parameters
        self.summary = summary
        self.notes = [n for n in notes if n]
        self.generated_at = generated_at
        self.landscape_mode = landscape_mode

    # ------------------------------------------------------------------------------------------ helpers
    def _param_line(self) -> str:
        return "   |   ".join(f"{k}: {_text(v) or '-'}" for k, v in self.parameters if k != "DOWNLOADED ON")

    def _widths(self) -> list[int]:
        """Character widths from the header and up to 2,000 rows."""
        sample = self.rows[:2000] + ([self.total] if self.total else [])
        out = []
        for c in self.columns:
            longest = max([len(c.label)] + [len(_text(r.get(c.key))) for r in sample])
            sub = len(_text((self.sub_header or {}).get(c.key)))
            out.append(max(8, min(60, max(longest, sub) + 2)))
        return out

    # ------------------------------------------------------------------------------------------ excel
    def excel(self) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.title = "REPORT"
        thin = Side(style="thin", color=GRID_HEX)
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        cell_style = NamedStyle(name="erp_cell", border=border, font=Font(name="Calibri", size=10),
                                alignment=Alignment(vertical="top"))
        num_style = NamedStyle(name="erp_num", border=border, font=Font(name="Calibri", size=10),
                               alignment=Alignment(horizontal="right", vertical="top"), number_format="#,##0")
        wb.add_named_style(cell_style)
        wb.add_named_style(num_style)
        head_fill = PatternFill("solid", start_color=HEADER_HEX, end_color=HEADER_HEX)
        sub_fill = PatternFill("solid", start_color=SUB_HEX, end_color=SUB_HEX)
        total_fill = PatternFill("solid", start_color=TOTAL_HEX, end_color=TOTAL_HEX)
        ncols = len(self.columns)
        last_letter = get_column_letter(max(ncols, 1))

        ws["A1"] = COMPANY
        ws["A1"].font = Font(name="Calibri", size=14, bold=True, color=HEADER_HEX)
        ws["A2"] = self.title
        ws["A2"].font = Font(name="Calibri", size=12, bold=True)
        ws["A3"] = self._param_line()
        ws["A3"].font = Font(name="Calibri", size=9, italic=True, color="4B5563")
        ws["A4"] = f"Generated on {self.generated_at}"
        ws["A4"].font = Font(name="Calibri", size=9, italic=True, color="4B5563")
        for r in (1, 2, 3, 4):
            ws.merge_cells(f"A{r}:{last_letter}{r}")

        header_row = 6
        for i, c in enumerate(self.columns, start=1):
            cell = ws.cell(row=header_row, column=i, value=c.label)
            cell.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            cell.fill = head_fill
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        last_header = header_row
        if self.sub_header:
            last_header += 1
            for i, c in enumerate(self.columns, start=1):
                cell = ws.cell(row=last_header, column=i, value=self.sub_header.get(c.key) or None)
                cell.font = Font(name="Calibri", size=9, bold=True)
                cell.fill = sub_fill
                cell.border = border
                cell.alignment = Alignment(horizontal="center")

        r = last_header
        for row in self.rows:
            r += 1
            for i, c in enumerate(self.columns, start=1):
                v = row.get(c.key)
                cell = ws.cell(row=r, column=i)
                if _is_number(c, v):
                    cell.value = v
                    cell.style = "erp_num"
                else:
                    cell.value = None if v in (None, "") else str(v)
                    cell.style = "erp_cell"
                    if c.align == "center":
                        cell.alignment = Alignment(horizontal="center", vertical="top")
        if not self.rows:
            r += 1
            ws.cell(row=r, column=1, value="No records for the selected filters.").font = Font(italic=True)
        if self.total:
            r += 1
            for i, c in enumerate(self.columns, start=1):
                v = self.total.get(c.key)
                cell = ws.cell(row=r, column=i, value=v if v not in ("",) else None)
                cell.font = Font(name="Calibri", size=10, bold=True)
                cell.fill = total_fill
                cell.border = border
                if _is_number(c, v):
                    cell.number_format = "#,##0"
                    cell.alignment = Alignment(horizontal="right")

        for i, w in enumerate(self._widths(), start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.row_dimensions[header_row].height = 30
        ws.freeze_panes = ws.cell(row=last_header + 1, column=2 if ncols > 12 else 1)
        if self.rows:
            ws.auto_filter.ref = f"A{header_row}:{last_letter}{last_header + len(self.rows)}"
        ws.page_setup.orientation = "landscape" if self.landscape_mode or ncols > 8 else "portrait"
        ws.page_setup.paperSize = ws.PAPERSIZE_A3 if ncols > 14 else ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = f"{header_row}:{last_header}"
        ws.oddFooter.center.text = "Page &P of &N"
        ws.oddFooter.left.text = f"{COMPANY} - {self.title}"
        ws.oddFooter.right.text = f"Generated {self.generated_at}"

        ps = wb.create_sheet("PARAMETERS & SUMMARY")
        for i, (label, value) in enumerate(self.parameters, start=1):
            h = ps.cell(row=1, column=i, value=label)
            h.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            h.fill = head_fill
            h.border = border
            h.alignment = Alignment(horizontal="center", wrap_text=True)
            v = ps.cell(row=2, column=i, value=value if value not in (None, "") else None)
            v.border = border
            v.alignment = Alignment(wrap_text=True, vertical="top")
            ps.column_dimensions[get_column_letter(i)].width = max(14, min(60, max(len(label), len(_text(value))) + 2))
        row = 4
        if self.summary:
            ps.cell(row=row, column=1, value="SUMMARY").font = Font(bold=True, color=HEADER_HEX)
            row += 1
            for k, v in self.summary.items():
                a = ps.cell(row=row, column=1, value=k.replace("_", " ").upper())
                a.border = border
                a.font = Font(bold=True)
                b = ps.cell(row=row, column=2, value=v)
                b.border = border
                row += 1
            row += 1
        for note in self.notes:
            ps.cell(row=row, column=1, value=note).font = Font(italic=True, size=9, color="4B5563")
            row += 1
        ps.cell(row=row + 1, column=1, value=f"Total rows in REPORT: {len(self.rows)}").font = Font(size=9)

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # ------------------------------------------------------------------------------------------ pdf
    def pdf(self) -> bytes:
        ensure_fonts_registered()
        ncols = len(self.columns)
        if ncols > 14:
            page = landscape(A3)
        elif self.landscape_mode or ncols > 7:
            page = landscape(A4)
        else:
            page = portrait(A4)
        font_size = 7.5 if ncols <= 10 else 6.5 if ncols <= 20 else 5.2
        margin = 24
        width = page[0] - 2 * margin
        cell = ParagraphStyle("erp_cell", fontName="UnicodeSans", fontSize=font_size, leading=font_size + 1.6)
        head = ParagraphStyle("erp_head", parent=cell, fontName="UnicodeSans-Bold", textColor=colors.white,
                              alignment=1)
        sub = ParagraphStyle("erp_sub", parent=cell, fontName="UnicodeSans-Bold", alignment=1,
                             fontSize=font_size - 0.8, leading=font_size + 0.8)
        bold = ParagraphStyle("erp_bold", parent=cell, fontName="UnicodeSans-Bold")

        weights = self._widths()
        total_w = sum(weights) or 1
        col_widths = [width * w / total_w for w in weights]
        def para(v: Any, i: int, style: ParagraphStyle = cell) -> Any:
            s = _text(v)
            # plain text only when it really fits on one line of its column; anything wider wraps
            if style is cell and stringWidth(s, "UnicodeSans", font_size) <= col_widths[i] - 4:
                return s
            return Paragraph(s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), style)

        data: list[list[Any]] = [[para(c.label, i, head) for i, c in enumerate(self.columns)]]
        repeat = 1
        if self.sub_header:
            data.append([para(self.sub_header.get(c.key), i, sub) for i, c in enumerate(self.columns)])
            repeat = 2
        for row in self.rows:
            data.append([para(row.get(c.key), i) for i, c in enumerate(self.columns)])
        if not self.rows:
            data.append(["No records for the selected filters."] + [""] * (ncols - 1))
        if self.total:
            data.append([para(self.total.get(c.key), i, bold) for i, c in enumerate(self.columns)])

        style = [
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#" + GRID_HEX)),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#" + HEADER_HEX)),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, -1), "UnicodeSans"),
            ("FONTSIZE", (0, 0), (-1, -1), font_size),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 1.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ]
        if self.sub_header:
            style.append(("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#" + SUB_HEX)))
        for i, c in enumerate(self.columns):
            if c.type == "number":
                style.append(("ALIGN", (i, repeat), (i, -1), "RIGHT"))
            elif c.align == "center":
                style.append(("ALIGN", (i, repeat), (i, -1), "CENTER"))
        if self.total:
            style.append(("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#" + TOTAL_HEX)))
        if not self.rows:
            style.append(("SPAN", (0, repeat), (-1, repeat)))
        table = Table(data, colWidths=col_widths, repeatRows=repeat)
        table.setStyle(TableStyle(style))

        title1 = ParagraphStyle("t1", fontName="UnicodeSans-Bold", fontSize=13, textColor=colors.HexColor("#" + HEADER_HEX))
        title2 = ParagraphStyle("t2", fontName="UnicodeSans-Bold", fontSize=11, spaceBefore=2)
        small = ParagraphStyle("sm", fontName="UnicodeSans", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#4B5563"))

        def esc(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        story: list[Any] = [
            Paragraph(COMPANY, title1),
            Paragraph(esc(self.title), title2),
            Paragraph(esc(self._param_line()), small),
            Paragraph(f"Generated on {esc(self.generated_at)}", small),
            Spacer(1, 6),
            table,
            Spacer(1, 10),
        ]
        params = [[Paragraph(esc(k), bold) for k, _ in self.parameters],
                  [Paragraph(esc(_text(v)), cell) for _, v in self.parameters]]
        if self.parameters:
            pt = Table(params, colWidths=[width / len(self.parameters)] * len(self.parameters))
            pt.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#" + GRID_HEX)),
                                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#" + SUB_HEX)),
                                    ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            block: list[Any] = [Paragraph("PARAMETERS &amp; SUMMARY", title2), Spacer(1, 3), pt]
            if self.summary:
                st = Table([[Paragraph(esc(k.replace("_", " ").upper()), bold), Paragraph(esc(_text(v)), cell)]
                            for k, v in self.summary.items()], colWidths=[width * 0.3, width * 0.2], hAlign="LEFT")
                st.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#" + GRID_HEX))]))
                block += [Spacer(1, 5), st]
            story.append(KeepTogether(block))
        for note in self.notes:
            story.append(Paragraph(esc(note), small))

        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=margin,
                                bottomMargin=40, title=self.title, author=COMPANY)
        generated = self.generated_at

        def canvas_maker(*args: Any, **kwargs: Any) -> NumberedCanvas:
            canv = NumberedCanvas(*args, **kwargs)
            canv.report_key = f"Generated {generated}"
            return canv

        doc.build(story, canvasmaker=canvas_maker)
        return buf.getvalue()
