"""Metric Handler: Stockist Call Average (TABLE)."""

from __future__ import annotations

from app.modules.dashboard.metrics.call_average_base import BaseCategoryCallAverageMetric


class StockistCallAverageMetric(BaseCategoryCallAverageMetric):
    key = "stockist_call_average"
    title = "Stockist Call Average"
    customer_type = "STOCKIST"
    calls_column_key = "stockist_calls"
    calls_column_label = "Stockist Calls"
