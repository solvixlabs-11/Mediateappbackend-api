"""Role-based report access, checked for EVERY report in the catalog through the real API.

Each person gets a unique marker in their name, their doctor's name and their meeting agenda, plus a visit,
an attendance and a meeting. Then every report each role can open is run (JSON) and exported (Excel), and the
output must not contain anyone outside that role's scope:

* MR A        -> only MR A (never MR B of the same team, MR C, or any Manager)
* Manager A   -> self + current team (MR A, MR B); never MR C or Manager B
* Admin       -> everyone
Direct API calls that name someone outside the scope, by run, export or the MR activity report, get 403.
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core.timezone import ist_today
from app.modules.attendance.models import Attendance
from app.modules.customers.models import Doctor
from app.modules.dcr.models import DcrVisit
from app.modules.meetings.models import Meeting
from app.modules.users.models import User
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _make, team  # noqa: F401

API = "/api/v1/reports"


@pytest.fixture(autouse=True)
def _catalog_rows() -> None:
    """The throw-away test database starts without catalog rows: load the real catalog (idempotent)."""
    from seed import seed_report_definitions

    with TestingSessionLocal() as db:
        seed_report_definitions.run(db)
        db.commit()


def _mark_people(client: TestClient, t: Team) -> dict[str, str]:
    """Give each person a unique name marker and a separate DATA marker (doctor, visit, meeting) per person.

    Keys "MR_A" etc. are names; "MR_A:data" are that person's records. An MR may see their own manager's NAME
    (e.g. a "Manager" column) but never that manager's data."""
    people = {"MR_A": (t.id_a, t.mr_a), "MR_B": (t.id_b, t.mr_b), "MR_C": (t.id_c, t.mr_c),
              "MGR_A": (t.id_mgr_a, t.mgr_a), "MGR_B": (t.id_mgr_b, t.mgr_b)}
    markers = {k: f"ZQ{k.replace('_', '')}{uuid.uuid4().hex[:6].upper()}" for k in people}
    markers |= {f"{k}:data": f"YD{k.replace('_', '')}{uuid.uuid4().hex[:6].upper()}" for k in people}
    today = ist_today()
    doctors = {k: _make(client, headers, "DOCTOR") for k, (_, headers) in people.items()}
    with TestingSessionLocal() as db:
        for k, (uid, _) in people.items():
            db.get(User, uid).full_name = f"Person {markers[k]}"
            m = markers[f"{k}:data"]
            db.get(Doctor, doctors[k]).full_name = f"Dr {m}"
            db.add(DcrVisit(user_id=uid, dcr_date=today, customer_type="DOCTOR", doctor_id=doctors[k],
                            call_time=dt.datetime.utcnow(), status="SUBMITTED", remarks=f"visit {m}"))
            db.add(Attendance(user_id=uid, date=today, status="PRESENT", check_in_time=dt.datetime.utcnow(),
                              check_in_latitude=18.52, check_in_longitude=73.85, remarks=f"att {m}"))
            start = dt.datetime.combine(today, dt.time(11, 0))
            db.add(Meeting(agenda=f"Agenda {m}", meeting_type="CYCLE_MEETING", start_date=start,
                           end_date=start + dt.timedelta(hours=1), created_by_id=uid, organiser_id=uid, status="APPLIED"))
        db.commit()
    return markers


def _filters_for(schema: dict, self_id: int | None = None) -> dict:
    today = ist_today()
    out: dict = {}
    for f in schema.get("fields", []):
        name, kind = f.get("name"), f.get("type")
        if kind == "date_range":
            out[name] = {"from": (today - dt.timedelta(days=7)).isoformat(), "to": today.isoformat()}
        elif name == "month":
            out[name] = str(today.month)
        elif name == "year":
            out[name] = str(today.year)
        elif f.get("required"):
            if kind == "select":
                out[name] = f.get("default") or (f.get("options") or [""])[0]
            elif kind == "multi_select" and name == "employees" and self_id:
                out[name] = [str(self_id)]
            elif kind == "date":
                out[name] = today.isoformat()
    return out


def _catalog(client: TestClient, headers: dict) -> list[dict]:
    res = client.get(API, headers=headers, params={"page_size": 100})
    assert res.status_code == 200, res.text
    return [i for i in res.json()["items"] if i["status"] == "AVAILABLE"]


def _xlsx_text(content: bytes) -> str:
    wb = load_workbook(io.BytesIO(content))
    return " ".join(str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None)


def _check_role(client: TestClient, headers: dict, self_id: int, markers: dict[str, str], forbidden: list[str],
                expected_visible: list[str]) -> list[str]:
    seen_reports = []
    visible_somewhere = dict.fromkeys(expected_visible, False)
    for item in _catalog(client, headers):
        key = item["key"]
        body = {"filters": _filters_for(item["filter_schema"], self_id), "page": 1, "page_size": 100}
        res = client.post(f"{API}/{key}/run", headers=headers, json=body)
        assert res.status_code == 200, (key, res.text)
        text = res.text
        for who in forbidden:
            assert markers[who] not in text, f"{key} leaks {who} to this role"
        for who in expected_visible:
            visible_somewhere[who] |= markers[who] in text
        exp = client.post(f"{API}/{key}/export?format=xlsx", headers=headers, json={"filters": body["filters"]})
        assert exp.status_code == 200, (key, exp.text)
        xtext = _xlsx_text(exp.content)
        for who in forbidden:
            assert markers[who] not in xtext, f"{key} Excel export leaks {who} to this role"
        seen_reports.append(key)
    assert all(visible_somewhere.values()), f"in-scope people missing from every report: {visible_somewhere}"
    return seen_reports


def test_mr_sees_only_their_own_data_in_every_report_and_export(client: TestClient, team: Team) -> None:
    markers = _mark_people(client, team)
    keys = _check_role(client, team.mr_a, team.id_a, markers,
                       forbidden=["MR_B", "MR_C", "MGR_B", "MR_B:data", "MR_C:data", "MGR_A:data", "MGR_B:data"],
                       expected_visible=["MR_A", "MR_A:data"])
    assert {"daily_call_report", "mr_attendance", "visit_list", "meeting_report"} <= set(keys)


def test_manager_sees_self_and_current_team_only(client: TestClient, team: Team) -> None:
    markers = _mark_people(client, team)
    _check_role(client, team.mgr_a, team.id_mgr_a, markers,
                forbidden=["MR_C", "MGR_B", "MR_C:data", "MGR_B:data"],
                expected_visible=["MR_A", "MR_B", "MGR_A", "MR_A:data", "MR_B:data", "MGR_A:data"])


def test_admin_sees_everyone(client: TestClient, team: Team) -> None:
    markers = _mark_people(client, team)
    res = client.post(f"{API}/daily_call_report/run", headers=team.admin,
                      json={"filters": {"month": str(ist_today().month), "year": str(ist_today().year)}, "page_size": 100})
    assert res.status_code == 200, res.text
    assert all(m in res.text for k, m in markers.items() if ":data" not in k)  # every person's day row


def test_naming_someone_outside_scope_is_refused_by_run_and_export(client: TestClient, team: Team) -> None:
    month = {"month": str(ist_today().month), "year": str(ist_today().year)}
    for headers, other in ((team.mr_a, team.id_b), (team.mr_a, team.id_mgr_a), (team.mgr_a, team.id_c),
                           (team.mgr_a, team.id_mgr_b)):
        body = {"filters": {**month, "employees": [str(other)]}}
        run = client.post(f"{API}/daily_call_report/run", headers=headers, json=body)
        assert run.status_code == 403 and run.headers.get("X-Error-Code") == "REPORT_SCOPE_DENIED"
        exp = client.post(f"{API}/daily_call_report/export?format=xlsx", headers=headers, json=body)
        assert exp.status_code == 403


def test_admin_only_and_manager_only_reports_are_closed_to_mrs(client: TestClient, team: Team) -> None:
    mr_keys = {i["key"] for i in _catalog(client, team.mr_a)}
    for key in ("management_summary", "planned_vs_actual", "not_login_web", "designation_visits_analysis"):
        assert key not in mr_keys
        res = client.post(f"{API}/{key}/run", headers=team.mr_a, json={"filters": {}})
        assert res.status_code == 403, (key, res.text)


def test_mr_activity_report_scope(client: TestClient, team: Team) -> None:
    month = {"month": ist_today().month, "year": ist_today().year}
    get = lambda h, uid: client.get(f"{API}/mr-activity", headers=h, params={"employee_id": uid, **month})  # noqa: E731
    assert get(team.mr_a, team.id_b).status_code == 403
    assert get(team.mgr_a, team.id_c).status_code == 403
    assert get(team.mgr_a, team.id_mgr_b).status_code == 403
    assert get(team.mgr_a, team.id_mgr_a).status_code == 200  # a Manager's own activity
    assert get(team.mgr_a, team.id_a).status_code == 200


def test_unavailable_reports_cannot_be_run(client: TestClient, team: Team) -> None:
    item = next(i for i in client.get(API, headers=team.admin, params={"page_size": 100}).json()["items"]
                if i["key"] == "unassigned_mr_division")
    assert item["status"] == "COMING_SOON" and item["unavailable_reason"]
    assert client.post(f"{API}/unassigned_mr_division/run", headers=team.admin, json={"filters": {}}).status_code == 400


def test_catalog_follows_the_role_policy_and_closed_reports_are_refused(client: TestClient, team: Team) -> None:
    from app.modules.reports.engine.catalog import MANAGER_REPORTS, MR_REPORTS

    def keys(headers: dict) -> set[str]:
        body = client.get(API, headers=headers, params={"page_size": 100}).json()
        return {i["key"] for i in body["items"]}, body["role"], body["scope_label"]

    mr, mr_role, mr_scope = keys(team.mr_a)
    mgr, mgr_role, mgr_scope = keys(team.mgr_a)
    admin, _, admin_scope = keys(team.admin)
    assert mr == MR_REPORTS & admin and mr_role == "MR" and mr_scope == "Only your own data"
    assert mgr == MANAGER_REPORTS & admin and mgr_role == "MANAGER" and mgr_scope == "You + your team (2 MRs)"
    assert mr < mgr < admin and admin_scope == "All employees"
    rng = {"date_range": {"from": ist_today().isoformat(), "to": ist_today().isoformat()}}
    for key in sorted(admin - mr):  # reports outside the MR policy: definition, run and export all refused
        assert client.get(f"{API}/{key}", headers=team.mr_a).status_code == 403, key
        assert client.post(f"{API}/{key}/run", headers=team.mr_a, json={"filters": rng}).status_code == 403, key
        assert client.post(f"{API}/{key}/export?format=pdf", headers=team.mr_a, json={"filters": rng}).status_code == 403, key
    for key in sorted(admin - mgr):
        assert client.post(f"{API}/{key}/run", headers=team.mgr_a, json={"filters": rng}).status_code == 403, key
        assert client.post(f"{API}/{key}/export?format=xlsx", headers=team.mgr_a, json={"filters": rng}).status_code == 403, key

