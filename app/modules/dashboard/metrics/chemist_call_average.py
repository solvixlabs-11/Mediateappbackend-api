"""Metric Handler: Chemist Call Average (TABLE)."""

from __future__ import annotations

from app.modules.dashboard.metrics.call_average_base import BaseCategoryCallAverageMetric


class ChemistCallAverageMetric(BaseCategoryCallAverageMetric):
    key = "chemist_call_average"
    title = "Chemist Call Average"
    customer_type = "CHEMIST"
    calls_column_key = "chemist_calls"
    calls_column_label = "Chemist Calls"
