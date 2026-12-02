"""Metric Handler: Doctor Call Average (TABLE)."""

from __future__ import annotations

from app.modules.dashboard.metrics.call_average_base import BaseCategoryCallAverageMetric


class DoctorCallAverageMetric(BaseCategoryCallAverageMetric):
    key = "doctor_call_average"
    title = "Doctor Call Average"
    customer_type = "DOCTOR"
    calls_column_key = "doctor_calls"
    calls_column_label = "Doctor Calls"
