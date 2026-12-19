"""Shared Call Average Metric Handler (TABLE) for Doctor, Chemist, and Stockist."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func

from app.modules.attendance.models import Attendance
from app.modules.dashboard.metrics.base import BaseMetricHandler, MetricHandlerContext
from app.modules.dashboard.schemas import MetricColumnItem, MetricDetailResponse
from app.modules.dcr.counting import counted_visit
from app.modules.dcr.models import DcrVisit

CALL_AVERAGE_TARGET = 8


def compute_call_average(visits_count: int, working_days: int) -> float:
    """Compute average calls per working day using existing business rule.

    If attendance days exist in the period, divide by attended working days.
    If no attendance record exists yet but visits were logged, treat as 1 active day.
    """
    days = working_days if working_days > 0 else (1 if visits_count > 0 else 0)
    return round(visits_count / days, 1) if days > 0 else 0.0


class BaseCategoryCallAverageMetric(BaseMetricHandler):
    """Parameterized Call Average handler shared by Doctor, Chemist, and Stockist."""

    kind = "TABLE"
    color_group = "success"
    customer_type: str
    calls_column_key: str
    calls_column_label: str
    target_average: int = CALL_AVERAGE_TARGET

    def get_summary_value(self, ctx: MetricHandlerContext) -> tuple[Any, str]:
        visits_count = (
            ctx.db.query(func.count(DcrVisit.id))
            .filter(
                DcrVisit.user_id == ctx.employee.id,
                counted_visit(),
                DcrVisit.customer_type == self.customer_type,
                DcrVisit.dcr_date >= ctx.from_date,
                DcrVisit.dcr_date <= ctx.to_date,
            )
            .scalar()
            or 0
        )

        working_days = (
            ctx.db.query(func.count(Attendance.id))
            .filter(
                Attendance.user_id == ctx.employee.id,
                Attendance.date >= ctx.from_date,
                Attendance.date <= ctx.to_date,
            )
            .scalar()
            or 0
        )

        avg = compute_call_average(int(visits_count), int(working_days))
        return avg, f"{avg:.1f}"

    def get_detail(self, ctx: MetricHandlerContext) -> MetricDetailResponse:
        all_dates = []
        cur = ctx.from_date
        while cur <= ctx.to_date:
            all_dates.append(cur)
            cur += timedelta(days=1)

        calls_query = (
            ctx.db.query(DcrVisit.dcr_date, func.count(DcrVisit.id))
            .filter(
                DcrVisit.user_id == ctx.employee.id,
                counted_visit(),
                DcrVisit.customer_type == self.customer_type,
                DcrVisit.dcr_date >= ctx.from_date,
                DcrVisit.dcr_date <= ctx.to_date,
            )
            .group_by(DcrVisit.dcr_date)
            .all()
        )
        calls_by_date = dict(calls_query)

        atts = (
            ctx.db.query(Attendance)
            .filter(
                Attendance.user_id == ctx.employee.id,
                Attendance.date >= ctx.from_date,
                Attendance.date <= ctx.to_date,
            )
            .all()
        )
        att_by_date = {a.date: a for a in atts}

        columns = [
            MetricColumnItem(key="date", label="Date", type="date"),
            MetricColumnItem(key="day_name", label="Day", type="string"),
            MetricColumnItem(key="is_working", label="Working Day", type="status"),
            MetricColumnItem(
                key=self.calls_column_key,
                label=self.calls_column_label,
                type="number",
                align="right",
            ),
            MetricColumnItem(key="target_avg", label="Target Avg", type="number", align="right"),
            MetricColumnItem(key="attendance_status", label="Attendance", type="string"),
            MetricColumnItem(key="running_avg", label="Running Average", type="number", align="right"),
        ]

        total = len(all_dates)
        reversed_dates = list(reversed(all_dates))
        paged_dates = reversed_dates[(ctx.page - 1) * ctx.page_size : ctx.page * ctx.page_size]

        total_calls = 0
        working_days_count = 0
        running_stats: dict[Any, float] = {}
        for d in all_dates:
            calls = calls_by_date.get(d, 0)
            is_att = d in att_by_date
            if is_att or calls > 0:
                working_days_count += 1
                total_calls += calls
                running_stats[d] = (
                    round(total_calls / working_days_count, 1) if working_days_count > 0 else 0.0
                )
            else:
                running_stats[d] = round(total_calls / max(1, working_days_count), 1)

        rows = []
        for d in paged_dates:
            calls = calls_by_date.get(d, 0)
            att = att_by_date.get(d)
            is_work = bool(att or calls > 0)
            rows.append(
                {
                    "id": str(d),
                    "date": d.isoformat(),
                    "day_name": d.strftime("%A"),
                    "is_working": "WORKING" if is_work else "HOLIDAY_OFF",
                    self.calls_column_key: calls,
                    "target_avg": self.target_average,
                    "attendance_status": "PRESENT" if att else ("FIELD_CALLS" if calls > 0 else "ABSENT"),
                    "running_avg": running_stats.get(d, 0.0),
                }
            )

        return MetricDetailResponse(
            meta=self.build_meta(ctx, columns),
            rows=rows,
            total=total,
            page=ctx.page,
            page_size=ctx.page_size,
        )
