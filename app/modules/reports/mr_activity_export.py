"""Excel & PDF export generators for the Complete Individual MR Activity Report."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.modules.reports.mr_activity_schemas import (
    MrActivityNewCustomerItem,
    MrActivityReportResponse,
    MrActivityVisitItem,
)
from app.modules.reports.pdf import NumberedCanvas, ensure_fonts_registered

DEEP_GREEN_HEX = "0C5D46"
SOFT_GREEN_HEX = "DCFCE7"
LIGHT_BG_HEX = "F3F7FA"
BORDER_HEX = "CBD5E1"


def _thin_border() -> Border:
    side = Side(style="thin", color=BORDER_HEX)
    return Border(left=side, right=side, top=side, bottom=side)


def _style_table_sheet(
    ws: Any,
    title: str,
    headers: list[str],
    rows: list[list[Any]],
    start_row: int = 1,
    empty_message: str = "No records found for the selected MR and date range.",
) -> int:
    """Write a formatted table block onto an openpyxl worksheet and return next free row."""
    header_fill = PatternFill(start_color=DEEP_GREEN_HEX, end_color=DEEP_GREEN_HEX, fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    title_fill = PatternFill(start_color=SOFT_GREEN_HEX, end_color=SOFT_GREEN_HEX, fill_type="solid")
    title_font = Font(name="Calibri", size=11, bold=True, color=DEEP_GREEN_HEX)
    zebra_fill = PatternFill(start_color=LIGHT_BG_HEX, end_color=LIGHT_BG_HEX, fill_type="solid")
    border = _thin_border()

    ws.cell(row=start_row, column=1, value=title).font = title_font
    for c_idx in range(1, max(2, len(headers) + 1)):
        ws.cell(row=start_row, column=c_idx).fill = title_fill

    hdr_row = start_row + 1
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=hdr_row, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[hdr_row].height = 24

    if not rows:
        empty_cell = ws.cell(row=hdr_row + 1, column=1, value=empty_message)
        empty_cell.font = Font(name="Calibri", size=10, italic=True, color="64748B")
        return hdr_row + 3

    for r_offset, row_vals in enumerate(rows):
        r_num = hdr_row + 1 + r_offset
        is_even = r_offset % 2 == 1
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_num, column=col_idx, value=val)
            cell.font = Font(name="Calibri", size=10, color="0F172A")
            cell.border = border
            cell.alignment = Alignment(
                horizontal="right" if isinstance(val, (int, float)) else "left",
                vertical="top",
                wrap_text=True,
            )
            if is_even:
                cell.fill = zebra_fill

    return hdr_row + 1 + len(rows) + 2


def _autofit_sheet(ws: Any, min_width: int = 12, max_width: int = 42) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            max_len = max(max_len, min(len(val_str), max_width))
        ws.column_dimensions[col_letter].width = max(min_width, min(max_width, max_len + 4))


def _visit_rows(items: list[MrActivityVisitItem]) -> list[list[Any]]:
    return [
        [
            i.customer_name,
            i.customer_code,
            i.speciality_or_contact,
            i.visit_date.isoformat(),
            i.visit_time,
            i.call_purpose,
            i.visit_type,
            i.remarks,
            i.gps_coordinates,
            i.gps_address,
            i.geofence_status,
            i.visit_status,
            i.review_status,
        ]
        for i in items
    ]


def _new_customer_rows(items: list[MrActivityNewCustomerItem]) -> list[list[Any]]:
    return [
        [
            i.name,
            i.code,
            i.created_date.isoformat(),
            i.area_name,
            i.city_name,
            i.approval_status,
            i.address,
        ]
        for i in items
    ]


def generate_mr_activity_excel(report: MrActivityReportResponse) -> bytes:
    """Build structured multi-sheet Excel workbook for Individual MR Activity Report."""
    wb = openpyxl.Workbook()
    h = report.header
    s = report.summary

    # 1. MR Summary Sheet
    ws_sum = wb.active
    ws_sum.title = "MR Summary"
    ws_sum["A1"] = "Mediate Healthcare - Individual MR Activity Report"
    ws_sum["A1"].font = Font(name="Calibri", size=15, bold=True, color=DEEP_GREEN_HEX)

    meta_rows = [
        ("MR Name", h.mr_name),
        ("Employee Code", h.employee_code),
        ("Territory", h.territory_name),
        ("Selected Date Range", f"{h.from_date.isoformat()} to {h.to_date.isoformat()}"),
        ("Report Generated At", h.generated_at),
    ]
    border = _thin_border()
    for idx, (lbl, val) in enumerate(meta_rows, start=3):
        c1 = ws_sum.cell(row=idx, column=1, value=lbl)
        c1.font = Font(name="Calibri", size=10, bold=True, color="0F172A")
        c1.fill = PatternFill(start_color=LIGHT_BG_HEX, end_color=LIGHT_BG_HEX, fill_type="solid")
        c1.border = border
        c2 = ws_sum.cell(row=idx, column=2, value=val)
        c2.font = Font(name="Calibri", size=10, color="0F172A")
        c2.border = border

    kpi_rows: list[list[Any]] = [
        ["Total Doctor Visits", s.total_doctor_visits, "-"],
        ["New Doctor Visits", s.new_doctor_visits, "-"],
        ["Doctor Call Average", round(s.doctor_call_average, 1), s.doctor_call_average_target],
        ["Total Chemist Visits", s.total_chemist_visits, "-"],
        ["New Chemist Visits", s.new_chemist_visits, "-"],
        ["Chemist Call Average", round(s.chemist_call_average, 1), s.chemist_call_average_target],
        ["Total Stockist Visits", s.total_stockist_visits, "-"],
        ["New Stockist Visits", s.new_stockist_visits, "-"],
        ["Stockist Call Average", round(s.stockist_call_average, 1), s.stockist_call_average_target],
        ["Missing Doctor", s.missing_doctor_count, "-"],
        ["Punch-in Time", s.punch_in_time, "-"],
        ["First Call Time", s.first_call_time, "-"],
        ["Last Call Time", s.last_call_time, "-"],
        ["Punch-out Time", s.punch_out_time, "-"],
        ["Total Working Duration", s.total_working_duration, "-"],
    ]
    _style_table_sheet(
        ws_sum,
        title="Activity Summary KPIs",
        headers=["Metric", "Actual Value", "Target"],
        rows=kpi_rows,
        start_row=10,
    )
    ws_sum.column_dimensions["A"].width = 32
    ws_sum.column_dimensions["B"].width = 34
    ws_sum.column_dimensions["C"].width = 14

    visit_headers = [
        "Customer Name",
        "Customer Code",
        "Speciality / Contact",
        "Visit Date",
        "Visit Time",
        "Call Purpose",
        "Visit Type",
        "Remarks",
        "GPS Coordinates",
        "GPS Address / Location",
        "Geofence",
        "Visit Status",
        "Review Status",
    ]
    new_cust_headers = [
        "Customer Name",
        "Code",
        "Created Date",
        "Area",
        "City",
        "Approval Status",
        "Address",
    ]

    # 2. Doctor Visits Sheet
    ws_doc = wb.create_sheet(title="Doctor Visits")
    ws_doc.freeze_panes = "A3"
    next_r = _style_table_sheet(
        ws_doc,
        title=f"Doctor Visits ({s.total_doctor_visits}) | Call Avg: {s.doctor_call_average:.1f} / {s.doctor_call_average_target}",
        headers=visit_headers,
        rows=_visit_rows(report.doctor_visits),
        start_row=1,
        empty_message="No doctor visits recorded in this date range.",
    )
    _style_table_sheet(
        ws_doc,
        title=f"New Doctors Enrolled ({s.new_doctor_visits})",
        headers=new_cust_headers,
        rows=_new_customer_rows(report.new_doctors),
        start_row=next_r,
        empty_message="No new doctors enrolled in this date range.",
    )
    _autofit_sheet(ws_doc)

    # 3. Chemist Visits Sheet
    ws_chem = wb.create_sheet(title="Chemist Visits")
    ws_chem.freeze_panes = "A3"
    next_r = _style_table_sheet(
        ws_chem,
        title=f"Chemist Visits ({s.total_chemist_visits}) | Call Avg: {s.chemist_call_average:.1f} / {s.chemist_call_average_target}",
        headers=visit_headers,
        rows=_visit_rows(report.chemist_visits),
        start_row=1,
        empty_message="No chemist visits recorded in this date range.",
    )
    _style_table_sheet(
        ws_chem,
        title=f"New Chemists Enrolled ({s.new_chemist_visits})",
        headers=new_cust_headers,
        rows=_new_customer_rows(report.new_chemists),
        start_row=next_r,
        empty_message="No new chemists enrolled in this date range.",
    )
    _autofit_sheet(ws_chem)

    # 4. Stockist Visits Sheet
    ws_stk = wb.create_sheet(title="Stockist Visits")
    ws_stk.freeze_panes = "A3"
    next_r = _style_table_sheet(
        ws_stk,
        title=f"Stockist Visits ({s.total_stockist_visits}) | Call Avg: {s.stockist_call_average:.1f} / {s.stockist_call_average_target}",
        headers=visit_headers,
        rows=_visit_rows(report.stockist_visits),
        start_row=1,
        empty_message="No stockist visits recorded in this date range.",
    )
    _style_table_sheet(
        ws_stk,
        title=f"New Stockists Enrolled ({s.new_stockist_visits})",
        headers=new_cust_headers,
        rows=_new_customer_rows(report.new_stockists),
        start_row=next_r,
        empty_message="No new stockists enrolled in this date range.",
    )
    _autofit_sheet(ws_stk)

    # 5. Attendance Sheet
    ws_att = wb.create_sheet(title="Attendance")
    ws_att.freeze_panes = "A3"
    att_rows = [
        [
            a.attendance_date.isoformat(),
            a.punch_in_time,
            a.punch_in_location,
            a.punch_in_gps,
            a.punch_out_time,
            a.punch_out_location,
            a.punch_out_gps,
            a.working_duration,
            a.attendance_status,
            a.verification_status,
            a.review_status,
        ]
        for a in report.attendance_records
    ]
    _style_table_sheet(
        ws_att,
        title=f"Attendance Details ({len(report.attendance_records)} days)",
        headers=[
            "Attendance Date",
            "Punch-in Time",
            "Punch-in Location",
            "Punch-in GPS",
            "Punch-out Time",
            "Punch-out Location",
            "Punch-out GPS",
            "Working Duration",
            "Status",
            "GPS Verification",
            "Review Status",
        ],
        rows=att_rows,
        start_row=1,
        empty_message="No attendance records found in this date range.",
    )
    _autofit_sheet(ws_att)

    # 6. Daily Activity Summary Sheet
    ws_daily = wb.create_sheet(title="Daily Activity Summary")
    ws_daily.freeze_panes = "A3"
    daily_rows = [
        [
            d.date.isoformat(),
            d.punch_in_time,
            d.first_call_time,
            d.doctor_visits,
            d.chemist_visits,
            d.stockist_visits,
            d.total_visits,
            d.last_call_time,
            d.punch_out_time,
            d.working_duration,
        ]
        for d in report.daily_summary
    ]
    _style_table_sheet(
        ws_daily,
        title="Date-wise Daily Activity Summary",
        headers=[
            "Date",
            "Punch-in Time",
            "First Call Time",
            "Doctor Visits",
            "Chemist Visits",
            "Stockist Visits",
            "Total Visits",
            "Last Call Time",
            "Punch-out Time",
            "Working Duration",
        ],
        rows=daily_rows,
        start_row=1,
    )
    _autofit_sheet(ws_daily)

    # 7. Missing Doctors Sheet
    ws_miss = wb.create_sheet(title="Missing Doctors")
    ws_miss.freeze_panes = "A3"
    miss_rows = [
        [
            m.doctor_name,
            m.code,
            m.speciality,
            m.category,
            m.area_name,
            m.last_visit_date,
            m.days_since_last_visit if m.days_since_last_visit is not None else "Never",
            m.status,
        ]
        for m in report.missing_doctors
    ]
    _style_table_sheet(
        ws_miss,
        title=f"Missing / Uncovered Doctors ({s.missing_doctor_count})",
        headers=[
            "Doctor Name",
            "Code",
            "Speciality",
            "Category",
            "Area",
            "Last Visit Date",
            "Days Since Last Visit",
            "Status",
        ],
        rows=miss_rows,
        start_row=1,
        empty_message="All territory doctors were covered during this date range.",
    )
    _autofit_sheet(ws_miss)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def generate_mr_activity_pdf(report: MrActivityReportResponse) -> bytes:
    """Build multi-section printable Landscape A4 PDF for Individual MR Activity Report."""
    ensure_fonts_registered()
    buffer = io.BytesIO()
    page_size = landscape(A4)
    left_margin = 28
    right_margin = 28
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=left_margin,
        rightMargin=right_margin,
        topMargin=28,
        bottomMargin=42,
    )
    usable_width = page_size[0] - left_margin - right_margin

    deep_green = colors.HexColor("#0C5D46")
    soft_green = colors.HexColor("#DCFCE7")
    navy_dark = colors.HexColor("#0F172A")
    bg_light = colors.HexColor("#F8FAFC")
    border_col = colors.HexColor("#CBD5E1")

    title_style = ParagraphStyle(
        "MrHeaderTitle",
        fontName="UnicodeSans-Bold",
        fontSize=14,
        textColor=colors.white,
        leading=18,
    )
    sub_style = ParagraphStyle(
        "MrHeaderSub",
        fontName="UnicodeSans",
        fontSize=9,
        textColor=colors.HexColor("#E2E8F0"),
        leading=12,
    )
    section_style = ParagraphStyle(
        "SectionTitle",
        fontName="UnicodeSans-Bold",
        fontSize=10.5,
        textColor=deep_green,
        leading=14,
        spaceBefore=6,
        spaceAfter=4,
    )
    th_style = ParagraphStyle(
        "TblHead",
        fontName="UnicodeSans-Bold",
        fontSize=7.5,
        textColor=colors.white,
        leading=9.5,
    )
    td_style = ParagraphStyle(
        "TblCell",
        fontName="UnicodeSans",
        fontSize=7.5,
        textColor=navy_dark,
        leading=9.5,
    )
    td_bold = ParagraphStyle(
        "TblCellBold",
        fontName="UnicodeSans-Bold",
        fontSize=7.5,
        textColor=navy_dark,
        leading=9.5,
    )
    empty_style = ParagraphStyle(
        "EmptyText",
        fontName="UnicodeSans",
        fontSize=8.5,
        textColor=colors.HexColor("#64748B"),
        leading=12,
    )

    h = report.header
    s = report.summary
    story: list[Any] = []

    # 1. Header Banner
    banner = Table(
        [
            [
                Paragraph("Mediate Healthcare • Individual MR Activity Report", title_style),
                Paragraph(f"Generated: {h.generated_at}", sub_style),
            ]
        ],
        colWidths=[usable_width * 0.68, usable_width * 0.32],
    )
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), deep_green),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, -1), 10),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    story.append(banner)
    story.append(Spacer(1, 8))

    # 2. MR Info Strip
    info_tbl = Table(
        [
            [
                Paragraph(f"<b>MR Name:</b> {h.mr_name}", td_style),
                Paragraph(f"<b>Employee Code:</b> {h.employee_code}", td_style),
                Paragraph(f"<b>Territory:</b> {h.territory_name}", td_style),
                Paragraph(f"<b>Date Range:</b> {h.from_date} to {h.to_date}", td_style),
            ]
        ],
        colWidths=[usable_width * 0.24, usable_width * 0.20, usable_width * 0.32, usable_width * 0.24],
    )
    info_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg_light),
                ("BOX", (0, 0), (-1, -1), 0.6, border_col),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, border_col),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(info_tbl)
    story.append(Spacer(1, 8))

    # 3. Summary KPI Table (3x5 grid)
    story.append(Paragraph("Summary Overview (Call Average Target = 8)", section_style))
    kpi_grid = [
        [
            Paragraph(f"<b>Doctor Visits:</b> {s.total_doctor_visits}", td_bold),
            Paragraph(f"<b>New Doctors:</b> {s.new_doctor_visits}", td_bold),
            Paragraph(f"<b>Doctor Call Avg:</b> {s.doctor_call_average:.1f} / {s.doctor_call_average_target}", td_bold),
            Paragraph(f"<b>Missing Doctors:</b> {s.missing_doctor_count}", td_bold),
            Paragraph(f"<b>Punch-in Time:</b> {s.punch_in_time}", td_bold),
        ],
        [
            Paragraph(f"<b>Chemist Visits:</b> {s.total_chemist_visits}", td_bold),
            Paragraph(f"<b>New Chemists:</b> {s.new_chemist_visits}", td_bold),
            Paragraph(f"<b>Chemist Call Avg:</b> {s.chemist_call_average:.1f} / {s.chemist_call_average_target}", td_bold),
            Paragraph(f"<b>First Call Time:</b> {s.first_call_time}", td_bold),
            Paragraph(f"<b>Punch-out Time:</b> {s.punch_out_time}", td_bold),
        ],
        [
            Paragraph(f"<b>Stockist Visits:</b> {s.total_stockist_visits}", td_bold),
            Paragraph(f"<b>New Stockists:</b> {s.new_stockist_visits}", td_bold),
            Paragraph(f"<b>Stockist Call Avg:</b> {s.stockist_call_average:.1f} / {s.stockist_call_average_target}", td_bold),
            Paragraph(f"<b>Last Call Time:</b> {s.last_call_time}", td_bold),
            Paragraph(f"<b>Working Duration:</b> {s.total_working_duration}", td_bold),
        ],
    ]
    kpi_tbl = Table(kpi_grid, colWidths=[usable_width / 5.0] * 5)
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), soft_green),
                ("BOX", (0, 0), (-1, -1), 0.7, deep_green),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#86EFAC")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(kpi_tbl)
    story.append(Spacer(1, 8))

    def _add_table_section(
        heading: str,
        col_specs: list[tuple[str, float]],
        raw_rows: list[list[Any]],
        empty_msg: str,
    ) -> None:
        story.append(Paragraph(heading, section_style))
        if not raw_rows:
            story.append(Paragraph(empty_msg, empty_style))
            story.append(Spacer(1, 6))
            return

        total_weight = sum(w for _, w in col_specs)
        col_widths = [usable_width * (w / total_weight) for _, w in col_specs]
        tbl_data = [[Paragraph(lbl, th_style) for lbl, _ in col_specs]]
        for r in raw_rows:
            tbl_data.append([Paragraph(str(val if val is not None else "-"), td_style) for val in r])

        tbl = Table(tbl_data, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), deep_green),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, bg_light]),
                    ("BOX", (0, 0), (-1, -1), 0.6, border_col),
                    ("INNERGRID", (0, 0), (-1, -1), 0.35, border_col),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 8))

    visit_cols = [
        ("Customer", 16),
        ("ID / Code", 9),
        ("Date & Time", 12),
        ("Purpose", 10),
        ("Remarks", 18),
        ("GPS Coords", 12),
        ("Location / Address", 15),
        ("Status / Review", 12),
    ]

    def _pdf_visit_rows(items: list[MrActivityVisitItem]) -> list[list[str]]:
        return [
            [
                f"{i.customer_name}\n({i.speciality_or_contact})",
                i.customer_code,
                f"{i.visit_date.isoformat()}\n{i.visit_time}",
                i.call_purpose,
                i.remarks,
                i.gps_coordinates,
                i.gps_address,
                f"{i.visit_status} / {i.geofence_status}\nReview: {i.review_status}",
            ]
            for i in items
        ]

    # A. Doctor Visit Details
    _add_table_section(
        f"A. Doctor Visit Details (Visits: {s.total_doctor_visits} | New: {s.new_doctor_visits} | Call Avg: {s.doctor_call_average:.1f} / 8)",
        visit_cols,
        _pdf_visit_rows(report.doctor_visits),
        "No doctor visits recorded in this date range.",
    )

    # B. Chemist Visit Details
    _add_table_section(
        f"B. Chemist Visit Details (Visits: {s.total_chemist_visits} | New: {s.new_chemist_visits} | Call Avg: {s.chemist_call_average:.1f} / 8)",
        visit_cols,
        _pdf_visit_rows(report.chemist_visits),
        "No chemist visits recorded in this date range.",
    )

    # C. Stockist Visit Details
    _add_table_section(
        f"C. Stockist Visit Details (Visits: {s.total_stockist_visits} | New: {s.new_stockist_visits} | Call Avg: {s.stockist_call_average:.1f} / 8)",
        visit_cols,
        _pdf_visit_rows(report.stockist_visits),
        "No stockist visits recorded in this date range.",
    )

    # D. Attendance Details
    _add_table_section(
        f"D. Attendance Details ({len(report.attendance_records)} records)",
        [
            ("Date", 10),
            ("Punch-in", 10),
            ("Punch-in Location & GPS", 22),
            ("Punch-out", 10),
            ("Punch-out Location & GPS", 22),
            ("Duration", 10),
            ("Status & Verification", 16),
        ],
        [
            [
                a.attendance_date.isoformat(),
                a.punch_in_time,
                f"{a.punch_in_location}\n({a.punch_in_gps})",
                a.punch_out_time,
                f"{a.punch_out_location}\n({a.punch_out_gps})",
                a.working_duration,
                f"{a.attendance_status} | {a.verification_status}\nReview: {a.review_status}",
            ]
            for a in report.attendance_records
        ],
        "No attendance records found in this date range.",
    )

    # E. Daily Activity Summary
    _add_table_section(
        "E. Daily Activity Summary",
        [
            ("Date", 11),
            ("Punch-in", 10),
            ("First Call", 10),
            ("Doctor", 8),
            ("Chemist", 8),
            ("Stockist", 8),
            ("Total", 8),
            ("Last Call", 10),
            ("Punch-out", 10),
            ("Duration", 11),
        ],
        [
            [
                d.date.isoformat(),
                d.punch_in_time,
                d.first_call_time,
                d.doctor_visits,
                d.chemist_visits,
                d.stockist_visits,
                d.total_visits,
                d.last_call_time,
                d.punch_out_time,
                d.working_duration,
            ]
            for d in report.daily_summary
        ],
        "No daily summary rows available.",
    )

    # F. Missing Doctor Details
    _add_table_section(
        f"F. Missing Doctors ({s.missing_doctor_count})",
        [
            ("Doctor Name", 24),
            ("Code", 12),
            ("Speciality", 16),
            ("Category", 10),
            ("Area", 16),
            ("Last Visit Date", 14),
            ("Status", 12),
        ],
        [
            [
                m.doctor_name,
                m.code,
                m.speciality,
                m.category,
                m.area_name,
                m.last_visit_date,
                m.status,
            ]
            for m in report.missing_doctors
        ],
        "All territory doctors were covered during this date range.",
    )

    def _make_canvas(*args: Any, **kwargs: Any) -> NumberedCanvas:
        c = NumberedCanvas(*args, **kwargs)
        c.report_key = f"MR-ACTIVITY-{h.employee_code}"
        return c

    doc.build(story, canvasmaker=_make_canvas)
    return buffer.getvalue()
