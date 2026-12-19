"""Metric Handler: Morning Calls (TABLE)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.modules.customers.naming import doctor_display_name
from app.modules.dashboard.metrics.base import (
    BaseMetricHandler,
    MetricHandlerContext,
    visit_ids_with_photo,
    visit_row_link,
)
from app.modules.dashboard.schemas import MetricColumnItem, MetricDetailResponse
from app.modules.dcr.counting import counted_visit
from app.modules.dcr.models import DcrVisit

settings = get_settings()


class MorningCallsMetric(BaseMetricHandler):
    key = "morning_calls"
    title = "Morning Call Details"
    kind = "TABLE"
    color_group = "primary"

    def _get_base_query(self, ctx: MetricHandlerContext):
        cutoff = getattr(settings, "VISITS_MORNING_CUTOFF_HOUR", 14)
        return (
            ctx.db.query(DcrVisit)
            .filter(
                DcrVisit.user_id == ctx.employee.id,
                counted_visit(),
                DcrVisit.dcr_date >= ctx.from_date,
                DcrVisit.dcr_date <= ctx.to_date,
                DcrVisit.call_time.isnot(None),
                func.datepart(func.text("hour"), DcrVisit.call_time) < cutoff,
            )
        )

    def get_summary_value(self, ctx: MetricHandlerContext) -> tuple[Any, str]:
        # Using Python filter to be safe across both SQLite & MSSQL
        visits = (
            ctx.db.query(DcrVisit)
            .filter(
                DcrVisit.user_id == ctx.employee.id,
                counted_visit(),
                DcrVisit.dcr_date >= ctx.from_date,
                DcrVisit.dcr_date <= ctx.to_date,
                DcrVisit.call_time.isnot(None),
            )
            .all()
        )
        cutoff = getattr(settings, "VISITS_MORNING_CUTOFF_HOUR", 14)
        count = sum(1 for v in visits if v.call_time and v.call_time.hour < cutoff)
        return count, str(count)

    def get_detail(self, ctx: MetricHandlerContext) -> MetricDetailResponse:
        visits_all = (
            ctx.db.query(DcrVisit)
            .options(
                selectinload(DcrVisit.doctor),
                selectinload(DcrVisit.chemist),
                selectinload(DcrVisit.hospital),
                selectinload(DcrVisit.stockist),
            )
            .filter(
                DcrVisit.user_id == ctx.employee.id,
                counted_visit(),
                DcrVisit.dcr_date >= ctx.from_date,
                DcrVisit.dcr_date <= ctx.to_date,
                DcrVisit.call_time.isnot(None),
            )
            .order_by(DcrVisit.dcr_date.desc(), DcrVisit.call_time.desc())
            .all()
        )

        cutoff = getattr(settings, "VISITS_MORNING_CUTOFF_HOUR", 14)
        filtered = [v for v in visits_all if v.call_time and v.call_time.hour < cutoff]
        total = len(filtered)

        columns = [
            MetricColumnItem(key="date", label="Date", type="date"),
            MetricColumnItem(key="time", label="Call Time", type="time"),
            MetricColumnItem(key="customer_name", label="Customer Name", type="string"),
            MetricColumnItem(key="customer_type", label="Type", type="string"),
            MetricColumnItem(key="area", label="Area", type="string"),
            MetricColumnItem(key="city", label="City", type="string"),
            MetricColumnItem(key="verified", label="Verified", type="status"),
        ]

        paged_visits = filtered[(ctx.page - 1) * ctx.page_size : ctx.page * ctx.page_size]

        with_photo = visit_ids_with_photo(ctx.db, [v.id for v in paged_visits])
        rows = []
        for v in paged_visits:
            cust_name = "Customer"
            city = "-"
            if v.doctor:
                cust_name = doctor_display_name(v.doctor.full_name)
                city = v.doctor.area.name if getattr(v.doctor, "area", None) else "-"
            elif v.chemist:
                cust_name = v.chemist.shop_name
                city = v.chemist.area.name if getattr(v.chemist, "area", None) else "-"
            elif v.hospital:
                cust_name = v.hospital.name
                city = v.hospital.area.name if getattr(v.hospital, "area", None) else "-"
            elif v.stockist:
                cust_name = v.stockist.agency_name
                city = v.stockist.area.name if getattr(v.stockist, "area", None) else "-"

            rows.append({
                "id": str(v.id),
                **visit_row_link(v.id, with_photo),
                "date": v.dcr_date.isoformat() if v.dcr_date else "-",
                "time": v.call_time.strftime("%H:%M") if v.call_time else "-",
                "customer_name": cust_name,
                "customer_type": v.customer_type.title() if v.customer_type else "-",
                "area": city,
                "city": city,
                "verified": "VERIFIED" if v.is_geofence_verified else "UNVERIFIED",
            })

        return MetricDetailResponse(
            meta=self.build_meta(ctx, columns),
            rows=rows,
            total=total,
            page=ctx.page,
            page_size=ctx.page_size,
        )
