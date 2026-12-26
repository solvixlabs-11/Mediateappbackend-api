"""The product is MEDIATE360. "Mediate Healthcare" is the company and stays in the ERP-style report header."""

import io
import re

import openpyxl
import pytest

from app.core.config import Settings
from app.main import app
from app.modules.notifications import catalog
from app.modules.reports import erp_export
from app.modules.reports.excel import ReportExcelGenerator
from app.modules.reports.pdf import NumberedCanvas, ReportPdfGenerator
from app.modules.reports.schemas import ReportMeta

PRODUCT = "MEDIATE360"
OLD_NAME = re.compile(r"mediate(?!360)", re.IGNORECASE)

META = ReportMeta(
    key="branding", title="Branding", group="Test", filters={}, scope_label="All", generated_at="2026-12-26 10:00"
)


def test_api_title_is_the_product_name() -> None:
    assert Settings.model_fields["PROJECT_NAME"].default == PRODUCT
    assert app.openapi()["info"]["title"] == PRODUCT


def test_push_texts_use_the_product_name() -> None:
    texts = [
        text
        for value in vars(catalog).values()
        if isinstance(value, dict)
        for pair in value.values()
        if isinstance(pair, tuple)
        for text in pair
        if isinstance(text, str)
    ]
    assert f"Open {PRODUCT} to view." in texts
    assert [t for t in texts if OLD_NAME.search(t)] == []


def test_excel_heading_uses_the_product_name() -> None:
    wb = openpyxl.load_workbook(io.BytesIO(ReportExcelGenerator(META, []).generate([], {})))
    headings = [ws["A1"].value for ws in wb.worksheets]
    assert f"{PRODUCT} - Field Operations" in headings


def test_pdf_heading_and_footer_use_the_product_name(monkeypatch: pytest.MonkeyPatch) -> None:
    generator = ReportPdfGenerator(META, [])
    heading = generator._build_header_band(500)._cellvalues[0][0].text
    assert PRODUCT in heading and not OLD_NAME.search(heading)

    drawn: list[str] = []
    original = NumberedCanvas.drawString

    def record(self, x, y, text, *args, **kwargs):
        drawn.append(text)
        return original(self, x, y, text, *args, **kwargs)

    monkeypatch.setattr(NumberedCanvas, "drawString", record)
    assert generator.generate([], {})[:4] == b"%PDF"
    assert f"Confidential • {PRODUCT} Field Operations" in drawn


def test_erp_report_header_keeps_the_company_name() -> None:
    assert erp_export.COMPANY == "MEDIATE HEALTHCARE"
