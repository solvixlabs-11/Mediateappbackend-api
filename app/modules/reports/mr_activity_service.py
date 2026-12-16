"""Service layer for the Complete Individual MR Activity Report."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.scope import ScopeContext, UserRole
from app.core.timezone import IST, format_ist, ist_today
from app.modules.approvals.models import RecordReview
from app.modules.attendance.models import Attendance
from app.modules.customers.models import Chemist, Doctor, Stockist
from app.modules.customers.naming import doctor_display_name
from app.modules.customers.scope import scope_filter, scope_for_user_ids
from app.modules.dashboard.metrics.call_average_base import (
    CALL_AVERAGE_TARGET,
    compute_call_average,
)
from app.modules.dcr.models import DcrVisit
from app.modules.reports.mr_activity_schemas import (
    MrActivityAttendanceItem,
    MrActivityDailySummaryItem,
    MrActivityEmployeeOption,
    MrActivityMissingDoctorItem,
    MrActivityNewCustomerItem,
    MrActivityReportHeader,
    MrActivityReportResponse,
    MrActivitySummaryCards,
    MrActivityVisitItem,
)
from app.modules.territories.models import UserTerritoryAssignment
from app.modules.users.models import Role, User
from app.modules.users.search import user_search_clause


def _format_duration(minutes: int | None) -> str:
    if minutes is None or minutes <= 0:
        return "Not Available"
    return f"{minutes // 60:02d}h {minutes % 60:02d}m"


def _format_gps(lat: float | None, lng: float | None) -> str:
    if lat is None or lng is None:
        return "Not Available"
    return f"{lat:.5f}, {lng:.5f}"


class MrActivityReportService:
    """Computes strictly scoped, N+1-free Individual MR Activity Reports."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _enforce_mr_access(self, context: ScopeContext, employee_id: int) -> User:
        """Verify caller is authorized to view `employee_id`'s activity report."""
        if context.role == UserRole.MR and employee_id != context.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="REPORT_SCOPE_DENIED: MRs can only access their own activity report.",
                headers={"X-Error-Code": "REPORT_SCOPE_DENIED"},
            )

        if context.role == UserRole.MANAGER:
            # A Manager sees their own activity and their current team's
            if employee_id != context.user_id and employee_id not in context.team_member_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="REPORT_SCOPE_DENIED: Selected MR is outside your assigned team.",
                    headers={"X-Error-Code": "REPORT_SCOPE_DENIED"},
                )

        employee = (
            self.db.query(User)
            .options(
                selectinload(User.role),
                selectinload(User.territory_assignments).joinedload(
                    UserTerritoryAssignment.territory
                ),
            )
            .filter(User.id == employee_id, User.is_deleted == False)  # noqa: E712
            .first()
        )
        if not employee:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Employee with ID {employee_id} not found.",
            )
        return employee

    def list_authorized_mrs(
        self, context: ScopeContext, search: str | None = None
    ) -> list[MrActivityEmployeeOption]:
        """Return MRs accessible to Admin (all active MRs) or Manager (assigned MRs only)."""
        if context.role == UserRole.MR:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="REPORT_SCOPE_DENIED: Administrative MR roster is restricted to Admin and Manager roles.",
                headers={"X-Error-Code": "REPORT_SCOPE_DENIED"},
            )

        query = (
            self.db.query(User)
            .join(User.role)
            .options(
                selectinload(User.role),
                selectinload(User.territory_assignments).joinedload(
                    UserTerritoryAssignment.territory
                ),
            )
            .filter(
                User.is_active == True,  # noqa: E712
                User.is_deleted == False,  # noqa: E712
            )
        )

        if context.role == UserRole.MANAGER:
            query = query.filter(User.id.in_([context.user_id, *context.team_member_ids]))
        else:
            query = query.filter(Role.code.in_(["MR", "MANAGER"]))

        if search and search.strip():
            query = query.filter(user_search_clause(search))

        users = query.order_by(User.full_name.asc()).all()
        options: list[MrActivityEmployeeOption] = []
        for u in users:
            terr_names = [
                f"{a.territory.name} ({a.territory.code})"
                for a in (u.territory_assignments or [])
                if a.unassigned_at is None and a.territory is not None
            ]
            options.append(
                MrActivityEmployeeOption(
                    id=u.id,
                    full_name=u.full_name,
                    employee_code=u.employee_code or f"EMP-{u.id:04d}",
                    territory_name=", ".join(terr_names) if terr_names else "Not Assigned",
                    role_code=u.role.code if u.role else "MR",
                )
            )
        return options

    def build_report(
        self,
        context: ScopeContext,
        employee_id: int,
        from_date: date,
        to_date: date,
        search: str | None = None,
    ) -> MrActivityReportResponse:
        """Compile complete, exact Individual MR Activity Report from genuine DB rows."""
        if from_date > to_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="from_date must be on or before to_date.",
            )

        employee = self._enforce_mr_access(context, employee_id)

        active_assignments = [
            a
            for a in (employee.territory_assignments or [])
            if a.unassigned_at is None and a.territory is not None
        ]
        terr_labels = [f"{a.territory.name} ({a.territory.code})" for a in active_assignments]
        territory_display = ", ".join(terr_labels) if terr_labels else "Not Assigned"

        # 1. Batch fetch DCR Visits in date range (non-deleted)
        visits = (
            self.db.query(DcrVisit)
            .options(
                selectinload(DcrVisit.doctor).joinedload(Doctor.area),
                selectinload(DcrVisit.chemist).joinedload(Chemist.area),
                selectinload(DcrVisit.stockist).joinedload(Stockist.area),
            )
            .filter(
                DcrVisit.user_id == employee.id,
                DcrVisit.deleted_at.is_(None),
                DcrVisit.dcr_date >= from_date,
                DcrVisit.dcr_date <= to_date,
            )
            .order_by(DcrVisit.dcr_date.desc(), DcrVisit.call_time.desc())
            .all()
        )

        # 2. Batch fetch Attendance records in date range
        attendances = (
            self.db.query(Attendance)
            .filter(
                Attendance.user_id == employee.id,
                Attendance.date >= from_date,
                Attendance.date <= to_date,
            )
            .order_by(Attendance.date.desc())
            .all()
        )

        # 3. Batch fetch Review statuses for visits and attendance
        visit_ids = [v.id for v in visits]
        att_ids = [a.id for a in attendances]
        visit_reviews: dict[int, str] = {}
        att_reviews: dict[int, str] = {}

        if visit_ids:
            for r in (
                self.db.query(RecordReview)
                .filter(
                    RecordReview.entity_type == "VISIT",
                    RecordReview.entity_id.in_(visit_ids),
                )
                .order_by(RecordReview.id.asc())
                .all()
            ):
                visit_reviews[r.entity_id] = r.decision

        if att_ids:
            for r in (
                self.db.query(RecordReview)
                .filter(
                    RecordReview.entity_type == "ATTENDANCE",
                    RecordReview.entity_id.in_(att_ids),
                )
                .order_by(RecordReview.id.asc())
                .all()
            ):
                att_reviews[r.entity_id] = r.decision

        # 4. Batch fetch newly enrolled customers created by this MR in window
        start_dt = datetime.combine(from_date, time.min)
        end_dt = datetime.combine(to_date, time.max)

        new_doc_rows = (
            self.db.query(Doctor)
            .options(joinedload(Doctor.area))
            .filter(
                Doctor.created_by == employee.id,
                Doctor.created_at >= start_dt,
                Doctor.created_at <= end_dt,
            )
            .order_by(Doctor.created_at.desc())
            .all()
        )
        new_chem_rows = (
            self.db.query(Chemist)
            .options(joinedload(Chemist.area))
            .filter(
                Chemist.created_by == employee.id,
                Chemist.created_at >= start_dt,
                Chemist.created_at <= end_dt,
            )
            .order_by(Chemist.created_at.desc())
            .all()
        )
        new_stk_rows = (
            self.db.query(Stockist)
            .options(joinedload(Stockist.area))
            .filter(
                Stockist.created_by == employee.id,
                Stockist.created_at >= start_dt,
                Stockist.created_at <= end_dt,
            )
            .order_by(Stockist.created_at.desc())
            .all()
        )

        # 5. Map visits by customer category (maintaining strict 1:1 count parity)
        doctor_visit_items: list[MrActivityVisitItem] = []
        chemist_visit_items: list[MrActivityVisitItem] = []
        stockist_visit_items: list[MrActivityVisitItem] = []

        for v in visits:
            cust_id: int | None = None
            cust_code = "Not Available"
            cust_name = f"Unknown {v.customer_type.title()}"
            spec_or_contact = "Not Available"
            addr = "Not Available"

            if v.customer_type == "DOCTOR":
                cust_id = v.doctor_id
                if v.doctor:
                    cust_code = v.doctor.code or f"DOC-{v.doctor.id}"
                    cust_name = doctor_display_name(v.doctor.full_name)
                    spec = v.doctor.specialization or "Not Available"
                    cat = v.doctor.category or ""
                    spec_or_contact = f"{spec} ({cat})" if cat else spec
                    addr = v.doctor.address or (
                        v.doctor.area.name if v.doctor.area else "Not Available"
                    )
            elif v.customer_type == "CHEMIST":
                cust_id = v.chemist_id
                if v.chemist:
                    cust_code = v.chemist.code or f"CHM-{v.chemist.id}"
                    cust_name = v.chemist.shop_name
                    spec_or_contact = v.chemist.contact_person or "Not Available"
                    addr = v.chemist.address or (
                        v.chemist.area.name if v.chemist.area else "Not Available"
                    )
            elif v.customer_type == "STOCKIST":
                cust_id = v.stockist_id
                if v.stockist:
                    cust_code = v.stockist.code or f"STK-{v.stockist.id}"
                    cust_name = v.stockist.agency_name
                    spec_or_contact = v.stockist.contact_person or "Not Available"
                    addr = v.stockist.address or (
                        v.stockist.area.name if v.stockist.area else "Not Available"
                    )

            purpose_label = v.call_purpose or v.visit_type or "Not Available"
            item = MrActivityVisitItem(
                id=v.id,
                customer_id=cust_id,
                customer_code=cust_code,
                customer_name=cust_name,
                customer_type=v.customer_type,
                speciality_or_contact=spec_or_contact,
                visit_date=v.dcr_date,
                visit_time=format_ist(v.call_time, "%I:%M %p") if v.call_time else "Not Available",
                call_purpose=purpose_label,
                visit_type=v.visit_type or "INDEPENDENT",
                remarks=v.remarks or "Not Available",
                latitude=v.latitude,
                longitude=v.longitude,
                gps_coordinates=_format_gps(v.latitude, v.longitude),
                gps_address=addr,
                is_geofence_verified=bool(v.is_geofence_verified),
                geofence_status="VERIFIED" if v.is_geofence_verified else "UNVERIFIED",
                visit_status=v.status or "SUBMITTED",
                review_status=visit_reviews.get(v.id, "Not Reviewed"),
            )

            if v.customer_type == "DOCTOR":
                doctor_visit_items.append(item)
            elif v.customer_type == "CHEMIST":
                chemist_visit_items.append(item)
            elif v.customer_type == "STOCKIST":
                stockist_visit_items.append(item)

        # Optional text search across detail rows (does NOT fabricate or hide summary unless filtered?
        # Keep authoritative totals matching all records in the date range; if search is supplied,
        # apply search consistently or return unfiltered totals — wait: Data Completeness Rule says
        # summary totals must match detailed records! So if search is applied, apply search to
        # detail rows or filter on frontend while keeping backend totals exact.)
        if search and search.strip():
            q = search.strip().lower()
            doctor_visit_items = [
                i
                for i in doctor_visit_items
                if q in i.customer_name.lower()
                or q in i.remarks.lower()
                or q in i.gps_address.lower()
                or q in i.customer_code.lower()
            ]
            chemist_visit_items = [
                i
                for i in chemist_visit_items
                if q in i.customer_name.lower()
                or q in i.remarks.lower()
                or q in i.gps_address.lower()
                or q in i.customer_code.lower()
            ]
            stockist_visit_items = [
                i
                for i in stockist_visit_items
                if q in i.customer_name.lower()
                or q in i.remarks.lower()
                or q in i.gps_address.lower()
                or q in i.customer_code.lower()
            ]

        def _map_new_customers(rows: list[Any], c_type: str) -> list[MrActivityNewCustomerItem]:
            mapped: list[MrActivityNewCustomerItem] = []
            for r in rows:
                name = (
                    doctor_display_name(r.full_name)
                    if c_type == "DOCTOR"
                    else (r.shop_name if c_type == "CHEMIST" else r.agency_name)
                )
                area_name = r.area.name if getattr(r, "area", None) else "Not Available"
                city_name = (
                    r.area.city.name
                    if getattr(r, "area", None) and getattr(r.area, "city", None)
                    else "Not Available"
                )
                mapped.append(
                    MrActivityNewCustomerItem(
                        id=r.id,
                        code=r.code or f"{c_type[:3]}-{r.id}",
                        name=name,
                        customer_type=c_type,
                        created_date=r.created_at.date() if r.created_at else from_date,
                        area_name=area_name,
                        city_name=city_name,
                        approval_status=getattr(r, "approval_status", "APPROVED") or "APPROVED",
                        address=r.address or "Not Available",
                    )
                )
            return mapped

        new_doctors = _map_new_customers(new_doc_rows, "DOCTOR")
        new_chemists = _map_new_customers(new_chem_rows, "CHEMIST")
        new_stockists = _map_new_customers(new_stk_rows, "STOCKIST")

        # 6. Map Attendance details
        attendance_items: list[MrActivityAttendanceItem] = []
        for a in attendances:
            if a.check_in_mock_flag or a.check_out_mock_flag:
                ver_status = "FLAGGED (Mock GPS)"
            elif a.check_in_latitude is not None:
                ver_status = "Verified GPS"
            else:
                ver_status = "Not Available"

            attendance_items.append(
                MrActivityAttendanceItem(
                    id=a.id,
                    attendance_date=a.date,
                    punch_in_time=format_ist(a.check_in_time, "%I:%M %p")
                    if a.check_in_time
                    else "Not Available",
                    punch_in_location=a.check_in_address or "Not Available",
                    punch_in_gps=_format_gps(a.check_in_latitude, a.check_in_longitude),
                    punch_in_latitude=a.check_in_latitude,
                    punch_in_longitude=a.check_in_longitude,
                    punch_out_time=format_ist(a.check_out_time, "%I:%M %p")
                    if a.check_out_time
                    else "Not Available",
                    punch_out_location=a.check_out_address or "Not Available",
                    punch_out_gps=_format_gps(a.check_out_latitude, a.check_out_longitude),
                    punch_out_latitude=a.check_out_latitude,
                    punch_out_longitude=a.check_out_longitude,
                    working_duration_minutes=a.total_work_minutes,
                    working_duration=_format_duration(a.total_work_minutes),
                    attendance_status=a.status or "PRESENT",
                    verification_status=ver_status,
                    review_status=att_reviews.get(a.id, "Not Reviewed"),
                )
            )

        # 7. Missing Doctors (doctors this MR created, not visited in date range; territory grants no access)
        visited_doc_ids = {
            v.doctor_id for v in visits if v.customer_type == "DOCTOR" and v.doctor_id
        }
        missing_doctor_items: list[MrActivityMissingDoctorItem] = []
        missing_query = (
            self.db.query(Doctor)
            .options(joinedload(Doctor.area))
            .filter(
                Doctor.is_active == True,  # noqa: E712
                Doctor.is_deleted == False,  # noqa: E712
                scope_filter(Doctor, scope_for_user_ids(self.db, [employee.id])),
            )
        )
        if visited_doc_ids:
            missing_query = missing_query.filter(Doctor.id.notin_(visited_doc_ids))
        missing_docs = missing_query.order_by(Doctor.full_name.asc()).all()

        missing_ids = [d.id for d in missing_docs]
        last_visit_map: dict[int, date] = {}
        if missing_ids:
            lv_rows = (
                self.db.query(DcrVisit.doctor_id, func.max(DcrVisit.dcr_date))
                .filter(
                    DcrVisit.doctor_id.in_(missing_ids),
                    DcrVisit.deleted_at.is_(None),
                )
                .group_by(DcrVisit.doctor_id)
                .all()
            )
            last_visit_map = {d_id: dt for d_id, dt in lv_rows if d_id and dt}

        today_ist = ist_today()
        for d in missing_docs:
            lv = last_visit_map.get(d.id)
            days_since = (today_ist - lv).days if lv else None
            missing_doctor_items.append(
                MrActivityMissingDoctorItem(
                    id=d.id,
                    code=d.code or f"DOC-{d.id}",
                    doctor_name=doctor_display_name(d.full_name),
                    speciality=d.specialization or "Not Available",
                    category=d.category or "Not Available",
                    area_name=d.area.name if d.area else "Not Available",
                    last_visit_date=lv.isoformat() if lv else "Never Visited",
                    days_since_last_visit=days_since,
                    status="UNCOVERED",
                )
            )

        # 8. Daily Activity Summary (date-wise rollup)
        visits_by_date: dict[date, list[DcrVisit]] = defaultdict(list)
        for v in visits:
            visits_by_date[v.dcr_date].append(v)

        att_by_date: dict[date, Attendance] = {a.date: a for a in attendances}

        daily_summary_items: list[MrActivityDailySummaryItem] = []
        # Include every date in range if <= 62 days, otherwise active dates so huge ranges remain fast
        span_days = (to_date - from_date).days + 1
        if span_days <= 62:
            cur = to_date
            target_dates: list[date] = []
            while cur >= from_date:
                target_dates.append(cur)
                cur -= timedelta(days=1)
        else:
            target_dates = sorted(set(visits_by_date.keys()) | set(att_by_date.keys()), reverse=True)

        for d in target_dates:
            day_visits = visits_by_date.get(d, [])
            day_att = att_by_date.get(d)
            day_call_times = [v.call_time for v in day_visits if v.call_time]
            dr_cnt = sum(1 for v in day_visits if v.customer_type == "DOCTOR")
            ch_cnt = sum(1 for v in day_visits if v.customer_type == "CHEMIST")
            st_cnt = sum(1 for v in day_visits if v.customer_type == "STOCKIST")
            daily_summary_items.append(
                MrActivityDailySummaryItem(
                    date=d,
                    punch_in_time=format_ist(day_att.check_in_time, "%I:%M %p")
                    if day_att and day_att.check_in_time
                    else "Not Available",
                    first_call_time=format_ist(min(day_call_times), "%I:%M %p")
                    if day_call_times
                    else "Not Available",
                    doctor_visits=dr_cnt,
                    chemist_visits=ch_cnt,
                    stockist_visits=st_cnt,
                    total_visits=len(day_visits),
                    last_call_time=format_ist(max(day_call_times), "%I:%M %p")
                    if day_call_times
                    else "Not Available",
                    punch_out_time=format_ist(day_att.check_out_time, "%I:%M %p")
                    if day_att and day_att.check_out_time
                    else "Not Available",
                    working_duration=_format_duration(
                        day_att.total_work_minutes if day_att else None
                    ),
                )
            )

        # 9. Summary Cards (always match authoritative counts)
        total_dr = len(doctor_visit_items)
        total_ch = len(chemist_visit_items)
        total_st = len(stockist_visit_items)
        working_days = len(attendances) if attendances else (1 if visits else 0)

        check_ins = [a.check_in_time for a in attendances if a.check_in_time]
        check_outs = [a.check_out_time for a in attendances if a.check_out_time]
        call_times = [v.call_time for v in visits if v.call_time]
        total_mins = sum(a.total_work_minutes or 0 for a in attendances) if attendances else None

        summary = MrActivitySummaryCards(
            total_doctor_visits=total_dr,
            new_doctor_visits=len(new_doctors),
            doctor_call_average=compute_call_average(total_dr, working_days),
            doctor_call_average_target=CALL_AVERAGE_TARGET,
            total_chemist_visits=total_ch,
            new_chemist_visits=len(new_chemists),
            chemist_call_average=compute_call_average(total_ch, working_days),
            chemist_call_average_target=CALL_AVERAGE_TARGET,
            total_stockist_visits=total_st,
            new_stockist_visits=len(new_stockists),
            stockist_call_average=compute_call_average(total_st, working_days),
            stockist_call_average_target=CALL_AVERAGE_TARGET,
            missing_doctor_count=len(missing_doctor_items),
            punch_in_time=format_ist(min(check_ins), "%I:%M %p") if check_ins else "Not Available",
            first_call_time=format_ist(min(call_times), "%I:%M %p") if call_times else "Not Available",
            last_call_time=format_ist(max(call_times), "%I:%M %p") if call_times else "Not Available",
            punch_out_time=format_ist(max(check_outs), "%I:%M %p") if check_outs else "Not Available",
            total_working_duration_minutes=total_mins,
            total_working_duration=_format_duration(total_mins),
        )

        header = MrActivityReportHeader(
            employee_id=employee.id,
            mr_name=employee.full_name,
            employee_code=employee.employee_code or f"EMP-{employee.id:04d}",
            territory_name=territory_display,
            from_date=from_date,
            to_date=to_date,
            generated_at=datetime.now(IST).strftime("%d-%b-%Y %I:%M %p IST"),
        )

        return MrActivityReportResponse(
            header=header,
            summary=summary,
            doctor_visits=doctor_visit_items,
            new_doctors=new_doctors,
            chemist_visits=chemist_visit_items,
            new_chemists=new_chemists,
            stockist_visits=stockist_visit_items,
            new_stockists=new_stockists,
            attendance_records=attendance_items,
            daily_summary=daily_summary_items,
            missing_doctors=missing_doctor_items,
        )
