"""MR Wise Doctor Chemist Call Report (ERP reference: MR_Wise_Doctor_Chemist_Call.xlsx).

One row per counted DCR visit, sorted by employee, customer name and visit time. Product columns of the reference
(PROD. CODE 1 / PROD. NAME 1) are not part of this system (products were removed; owner decision 2026-12-18).

* HOSPITAL NAME / CATEGORY for a doctor: the linked hospital(s) (primary first) and hospital type; the doctor's
  clinic name when no hospital is linked. Chemist / stockist rows show NA like the reference.
* ADDRESS: the address captured with the visit photo; else the visit's GPS coordinates; blank when none.
* VISIT TYPES: the call purpose and visit type recorded with the call.
* WORK WITH: the Manager who joined the call, as NAME - [TERRITORY ( CODE)].
* IMAGE URL: the visit photo's download path (needs the same login), else "No Image Found".
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import Chemist, Doctor, Hospital, HospitalDoctor, Stockist
from app.modules.dcr.models import DcrVisitPhoto
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    DATE_RANGE_FILTER,
    PEOPLE_FILTERS,
    VISIT_RULE,
    counted_visits,
    fmt_date,
    fmt_dt,
    report_people,
    selection_label,
    territories_of,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates
from app.modules.users.models import User

TYPE_FILTER = {
    "DOCTOR_CHEMIST": ("DOCTOR", "CHEMIST"),
    "DOCTOR": ("DOCTOR",),
    "CHEMIST": ("CHEMIST",),
    "STOCKIST": ("STOCKIST",),
    "HOSPITAL": ("HOSPITAL",),
    "ALL": ("DOCTOR", "CHEMIST", "STOCKIST", "HOSPITAL"),
}


def _words(value: str | None) -> str:
    return (value or "").replace("_", " ").upper()


class MrWiseDoctorChemistCallReport(BaseReport):
    key = "doctor_chemist_call"
    title = "MR Wise Doctor Chemist Call Report"
    group = "Field Activity"
    description = ("Every doctor and chemist call with territory, customer details, hospital, visit time, "
                   "location, visit type, joint work, photo and remarks.")
    landscape = True
    erp_layout = True
    max_range_days = 366
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [
        DATE_RANGE_FILTER, *PEOPLE_FILTERS,
        {"name": "customer_type", "label": "Customer Type", "type": "select",
         "options": list(TYPE_FILTER), "default": "DOCTOR_CHEMIST"},
    ]
    footer = (f"{VISIT_RULE} Times in IST. Address = address captured with the visit photo, else the GPS "
              "coordinates of the call. Image URL needs a signed-in session.")

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="emp_name", label="EMP. NAME", type="string"),
            ReportColumn(key="territory_code", label="TERRITORY CODE", type="string", align="center"),
            ReportColumn(key="territory_name", label="TERRITORY NAME", type="string"),
            ReportColumn(key="customer_name", label="CUSTOMER NAME", type="string"),
            ReportColumn(key="speciality", label="DOCTOR SPECIALITY", type="string"),
            ReportColumn(key="degree", label="DEGREE", type="string"),
            ReportColumn(key="hospital_name", label="HOSPITAL NAME", type="string"),
            ReportColumn(key="hospital_category", label="HOSPITAL CATEGORY NAME", type="string"),
            ReportColumn(key="type", label="TYPE", type="string", align="center"),
            ReportColumn(key="visit_date", label="VISIT DATE", type="string", align="center"),
            ReportColumn(key="address", label="ADDRESS", type="string"),
            ReportColumn(key="visit_types", label="VISIT TYPES", type="string"),
            ReportColumn(key="work_with", label="WORK WITH", type="string"),
            ReportColumn(key="image_url", label="IMAGE URL", type="string"),
            ReportColumn(key="remarks", label="REMARKS", type="string"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        if not first or not last:
            return []
        types = TYPE_FILTER.get(str(filters.get("customer_type") or "DOCTOR_CHEMIST").upper(), TYPE_FILTER["ALL"])
        people = report_people(db, filters, user_ids)
        names = {u.id: u.full_name for u in people}
        visits = [v for v in counted_visits(db, list(names), first, last) if v.customer_type in types]
        if not visits:
            return []

        def load(model: Any, attr: str) -> dict[int, Any]:
            wanted = {getattr(v, attr) for v in visits if getattr(v, attr)}
            return {o.id: o for o in db.execute(select(model).where(model.id.in_(wanted or {0}))).scalars()}

        doctors, chemists = load(Doctor, "doctor_id"), load(Chemist, "chemist_id")
        stockists, hospitals = load(Stockist, "stockist_id"), load(Hospital, "hospital_id")
        links: dict[int, list[tuple[bool, Hospital]]] = defaultdict(list)
        for hd, h in db.execute(
            select(HospitalDoctor, Hospital).join(Hospital, Hospital.id == HospitalDoctor.hospital_id)
            .where(HospitalDoctor.doctor_id.in_(set(doctors) or {0}))
        ).all():
            links[hd.doctor_id].append((bool(hd.is_primary), h))
        photos = {p.dcr_visit_id: p for p in db.execute(
            select(DcrVisitPhoto).where(DcrVisitPhoto.dcr_visit_id.in_([v.id for v in visits]))).scalars()}
        joint_ids = {v.joint_manager_id for v in visits if v.joint_manager_id}
        joint = {u.id: u.full_name for u in db.execute(select(User).where(User.id.in_(joint_ids or {0}))).scalars()}
        terr = territories_of(db, set(names) | joint_ids)

        rows = []
        for v in visits:
            t_name, t_code = terr.get(v.user_id, ("", ""))
            speciality = degree = hosp = hosp_cat = ""
            if v.customer_type == "DOCTOR":
                d = doctors.get(v.doctor_id)
                customer = d.full_name if d else ""
                speciality, degree = (d.specialization or "", d.qualification or "") if d else ("", "")
                linked = sorted(links.get(v.doctor_id, []), key=lambda x: (not x[0], x[1].name))
                if linked:
                    hosp = ", ".join(h.name for _, h in linked)
                    hosp_cat = ", ".join(dict.fromkeys(h.type for _, h in linked if h.type))
                elif d and d.clinic_name:
                    hosp = d.clinic_name
            elif v.customer_type == "HOSPITAL":
                h = hospitals.get(v.hospital_id)
                customer = h.name if h else ""
                hosp, hosp_cat = (h.name, h.type or "") if h else ("", "")
            else:
                c = chemists.get(v.chemist_id) if v.customer_type == "CHEMIST" else stockists.get(v.stockist_id)
                customer = (c.shop_name if v.customer_type == "CHEMIST" else c.agency_name) if c else ""
                hosp = hosp_cat = "NA"
            photo = photos.get(v.id)
            if photo and photo.address_text:
                address = photo.address_text
            elif v.latitude is not None and v.longitude is not None:
                address = f"GPS {v.latitude:.6f}, {v.longitude:.6f}"
            else:
                address = ""
            purpose = f"{_words(v.call_purpose)} CALL" if v.call_purpose else ""
            vtype = _words(v.visit_type)
            work_with = ""
            if v.joint_manager_id and v.joint_manager_id in joint:
                jt = terr.get(v.joint_manager_id)
                work_with = f"{joint[v.joint_manager_id]} - [{jt[0]} ( {jt[1]})]" if jt else joint[v.joint_manager_id]
            rows.append({
                "emp_name": names.get(v.user_id, ""),
                "territory_code": t_code,
                "territory_name": t_name,
                "customer_name": customer,
                "speciality": speciality,
                "degree": degree,
                "hospital_name": hosp,
                "hospital_category": hosp_cat,
                "type": v.customer_type,
                "visit_date": fmt_dt(v.call_time),
                "address": address,
                "visit_types": " / ".join(x for x in (purpose, vtype) if x),
                "work_with": work_with,
                "image_url": f"/api/v1/files/{photo.file_id}/download" if photo else "No Image Found",
                "remarks": v.remarks or "",
                "_sort": (names.get(v.user_id, "").lower(), customer.lower(), v.call_time or datetime.min),
            })
        rows.sort(key=lambda r: r.pop("_sort"))
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        out = {
            "total_doctors": sum(1 for i in items if i.get("type") == "DOCTOR"),
            "total_chemists": sum(1 for i in items if i.get("type") == "CHEMIST"),
        }
        for t in ("STOCKIST", "HOSPITAL"):
            n = sum(1 for i in items if i.get("type") == t)
            if n:
                out[f"total_{t.lower()}s"] = n
        out["total_calls"] = len(items)
        return out

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        first, last = ctx["period"]
        s = ctx.get("summary") or {}
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("TOTAL DOCTORS", s.get("total_doctors", 0)),
            ("TOTAL CHEMISTS", s.get("total_chemists", 0)),
            ("EMP. NAMES", selection_label(ctx["db"], filters, people)),
            ("FROM DATE", fmt_date(first)),
            ("TO DATE", fmt_date(last)),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(MrWiseDoctorChemistCallReport)
