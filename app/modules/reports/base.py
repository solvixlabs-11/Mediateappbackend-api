"""Base report definition and registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.reports.schemas import (
    ReportCatalogItem,
    ReportColumn,
    ReportFilterParams,
    ReportFilterSchema,
)


class BaseReport(ABC):
    """Abstract base class for all report definitions."""

    key: str
    title: str
    group: str
    description: str
    landscape: bool = False
    allowed_roles: list[str] = ["ADMIN", "MANAGER", "MR"]
    filter_schema: ReportFilterSchema = ReportFilterSchema()
    status: str = "NOW"  # "NOW", "P8", "SALES", "ASK"
    is_ready: bool = True
    coming_soon_reason: str | None = None
    report_number: int | None = None
    # What this report counts (shown under the table and added to exports). Reports override it where it matters.
    footer: str = "Counts only records that are not deleted, within your access scope."
    # Filters this report applies beyond the period and the employee scope (see engine/catalog.py).
    extra_filters: frozenset[str] = frozenset()
    # Catalog entry for a report that has no row in the report_definitions table (sort_order, filter_schema).
    catalog: dict[str, Any] | None = None
    # Set when the report cannot give correct numbers with the data this system has: shown as unavailable.
    unavailable: str | None = None
    # Filters declared in code. When set they replace the stored catalog row's fields (no database write needed).
    filter_fields: list[dict[str, Any]] | None = None
    # Longest date range (days) the report accepts.
    max_range_days: int = 92
    # ERP layout exports: a REPORT sheet and a PARAMETERS & SUMMARY sheet (see erp_export.py).
    erp_layout: bool = False

    def columns_for(self, filters: dict[str, Any]) -> list[ReportColumn]:
        """Columns for this request; reports with month/date columns override it."""
        return self.get_columns()

    def sub_header(self, filters: dict[str, Any]) -> dict[str, str] | None:
        """Optional second header row (column key -> text), e.g. the day name under each date column."""
        return None

    def total_row(self, items: list[dict[str, Any]], filters: dict[str, Any]) -> dict[str, Any] | None:
        """Optional grand-total row appended after the data (screen and exports)."""
        return None

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        """Ordered (label, value) pairs of the PARAMETERS & SUMMARY sheet. ``ctx`` carries ``user_detail``,
        ``downloaded_on``, ``period`` (first, last dates) and ``employees_label``."""
        return []

    @abstractmethod
    def get_columns(self) -> list[ReportColumn]:
        """Return table columns specification."""
        pass

    @abstractmethod
    def run_query(
        self,
        db: Session,
        filters: ReportFilterParams,
        user_ids: list[int] | None,
        start_utc: datetime | None,
        end_utc: datetime | None,
    ) -> list[dict[str, Any]]:
        """Execute database query and return formatted row dictionaries."""
        pass

    @abstractmethod
    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Compute aggregate summary KPIs for the report results."""
        pass

    def get_layout_hints(self) -> dict[str, Any]:
        """Return visual hints for PDF and Excel rendering."""
        return {
            "landscape": self.landscape,
            "group_by_date": self.key in ["dcr_detailed", "mr_wise_visits"],
        }


class ReportRegistry:
    """Registry maintaining active report definitions."""

    _registry: dict[str, type[BaseReport]] = {}

    @classmethod
    def register(cls, report_cls: type[BaseReport]) -> None:
        """Register a report definition class."""
        cls._registry[report_cls.key] = report_cls

    @classmethod
    def get(cls, key: str) -> BaseReport | None:
        """Retrieve instantiated report by key."""
        cls_ = cls._registry.get(key)
        return cls_() if cls_ else None

    @classmethod
    def list_for_role(cls, role: str) -> list[ReportCatalogItem]:
        """Return catalog items accessible to the specified user role."""
        catalog: list[ReportCatalogItem] = []
        for report_cls in cls._registry.values():
            if role in report_cls.allowed_roles:
                catalog.append(
                    ReportCatalogItem(
                        key=report_cls.key,
                        title=report_cls.title,
                        group=report_cls.group,
                        description=report_cls.description,
                        filter_schema=report_cls.filter_schema,
                        available_formats=["json", "xlsx", "pdf"] if report_cls.is_ready else [],
                        status=report_cls.status,
                        is_ready=report_cls.is_ready,
                        coming_soon_reason=report_cls.coming_soon_reason,
                        report_number=report_cls.report_number,
                    )
                )
        # Order by report_number (1 to 26)
        catalog.sort(key=lambda r: (r.report_number or 999, r.title))
        return catalog

    @classmethod
    def get_all(cls) -> list[type[BaseReport]]:
        """Return list of all registered report classes."""
        return list(cls._registry.values())

    @classmethod
    def list_keys(cls) -> list[str]:
        """Return list of all registered report keys."""
        return list(cls._registry.keys())
