"""Morning / Evening calls are split by the IST hour, and the employee card matches its drill-down lists.

call_time is stored in UTC. Before the fix the drill-downs used the UTC hour, so a 2:18 PM IST call was listed as a
morning call and a 2:39 AM IST call as an evening call, while the card (already IST) showed other numbers.
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.modules.dashboard.metrics.base import is_morning_call
from app.modules.dcr.models import DcrVisit
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, team  # noqa: F401

DAY = dt.date(2026, 12, 16)
UTC_CALLS = {  # UTC call_time -> IST
    dt.datetime(2026, 12, 16, 7, 56): "01:26 PM",  # morning
    dt.datetime(2026, 12, 16, 8, 48): "02:18 PM",  # evening (UTC hour 8 looked like morning)
    dt.datetime(2026, 12, 15, 21, 9): "02:39 AM",  # morning (UTC hour 21 looked like evening)
}


def test_is_morning_call_uses_the_ist_hour() -> None:
    assert [is_morning_call(t) for t in UTC_CALLS] == [True, False, True]


def test_card_and_drilldowns_agree_in_ist(client: TestClient, team: Team) -> None:
    with TestingSessionLocal() as db:
        for call_time in UTC_CALLS:
            db.add(DcrVisit(user_id=team.id_a, dcr_date=DAY, customer_type="CHEMIST", call_time=call_time,
                            status="SUBMITTED"))
        db.commit()
    params = {"from": DAY.isoformat(), "to": DAY.isoformat()}

    summary = client.get("/api/v1/dashboard/visits-summary", headers=team.admin,
                         params={**params, "employee_ids": [team.id_a]})
    assert summary.status_code == 200, summary.text
    card = {m["key"]: m["value"] for m in summary.json()["items"][0]["metrics"]}
    assert (card["morning_calls"], card["evening_calls"]) == (2, 1)

    def times(metric: str) -> list[str]:
        res = client.get(f"/api/v1/dashboard/visits-summary/{team.id_a}/metrics/{metric}", headers=team.admin,
                         params=params)
        assert res.status_code == 200, res.text
        return sorted(row["time"] for row in res.json()["rows"])

    assert times("morning_calls") == ["01:26 PM", "02:39 AM"]
    assert times("evening_calls") == ["02:18 PM"]
