"""DCR database repository."""

import uuid
from datetime import date, datetime

from sqlalchemy.orm import Session, joinedload, lazyload, load_only, selectinload

from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.dcr.models import (
    DcrPostCallAnalysis,
    DcrVisit,
    FollowUp,
)
from app.modules.dcr.photo_stamp import photos_table_ready


def _visit_load_options(db: Session):
    """Related rows for a visit response, each fetched by its own ``IN (...)`` query.

    Joining all six tables onto the wide visit row (nvarchar(max) columns) made SQL Server wait ~25 s for a
    memory grant even for a handful of rows; separate small queries take well under a second.
    The photo is loaded the same way (one query for the page instead of one per visit), but only where the
    ``dcr_visit_photos`` table exists: the response leaves the photo out otherwise."""
    options = [
        selectinload(DcrVisit.doctor),
        selectinload(DcrVisit.chemist),
        selectinload(DcrVisit.hospital),
        selectinload(DcrVisit.stockist),
        selectinload(DcrVisit.user),
        selectinload(DcrVisit.post_call_analysis),
    ]
    if photos_table_ready(db):
        options.append(selectinload(DcrVisit.photo))
    return tuple(options)


class DcrRepository:
    """Repository handling database operations for DCR visits and Follow-ups."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # 1. DCR VISITS
    def get_dcr_visit_by_id(self, dcr_id: int) -> DcrVisit | None:
        """Fetch DCR visit by ID with relations."""
        return (
            self.db.query(DcrVisit)
            .options(*_visit_load_options(self.db))
            .filter(DcrVisit.id == dcr_id)
            .first()
        )

    def get_dcr_by_uuid(self, client_uuid: str, user_id: int) -> DcrVisit | None:
        """Fetch DCR visit by client_uuid for idempotency."""
        return (
            self.db.query(DcrVisit)
            .options(*_visit_load_options(self.db))
            .filter(DcrVisit.client_uuid == client_uuid, DcrVisit.user_id == user_id)
            .first()
        )

    def create_dcr_visit(
        self,
        user_id: int,
        dcr_date: date,
        customer_type: str,
        doctor_id: int | None = None,
        chemist_id: int | None = None,
        hospital_id: int | None = None,
        stockist_id: int | None = None,
        visit_type: str = "INDEPENDENT",
        call_purpose: str | None = None,
        joint_manager_id: int | None = None,
        call_time: datetime | None = None,
        call_duration_minutes: int = 15,
        latitude: float | None = None,
        longitude: float | None = None,
        location_accuracy: float | None = None,
        distance_to_customer_meters: float | None = None,
        is_geofence_verified: bool = False,
        geofence_radius_meters: float = 200.0,
        is_mock_location: bool = False,
        remarks: str | None = None,
        status: str = "SUBMITTED",
        client_uuid: str | None = None,
        plan_entry_id: int | None = None,
        visit_area_id: int | None = None,
        is_off_plan: bool | None = None,
        off_plan_reason: str | None = None,
        deviation_id: int | None = None,
    ) -> DcrVisit:
        """Create primary DCR visit row."""
        dcr = DcrVisit(
            user_id=user_id,
            dcr_date=dcr_date,
            customer_type=customer_type,
            doctor_id=doctor_id,
            chemist_id=chemist_id,
            hospital_id=hospital_id,
            stockist_id=stockist_id,
            visit_type=visit_type,
            call_purpose=call_purpose,
            joint_manager_id=joint_manager_id,
            call_time=call_time or datetime.utcnow(),
            call_duration_minutes=call_duration_minutes,
            latitude=latitude,
            longitude=longitude,
            location_accuracy=location_accuracy,
            distance_to_customer_meters=distance_to_customer_meters,
            is_geofence_verified=is_geofence_verified,
            geofence_radius_meters=geofence_radius_meters,
            is_mock_location=is_mock_location,
            remarks=remarks,
            status=status,
            client_uuid=client_uuid or str(uuid.uuid4()),
            plan_entry_id=plan_entry_id,
            visit_area_id=visit_area_id,
            is_off_plan=is_off_plan,
            off_plan_reason=off_plan_reason,
            deviation_id=deviation_id,
        )
        self.db.add(dcr)
        self.db.flush()
        return dcr

    def add_post_call_analysis(
        self,
        dcr_visit_id: int,
        call_outcome: str,
        doctor_feedback: str | None = None,
        prescription_commitment: str = "HIGH",
        next_visit_date: date | None = None,
        follow_up_required: bool = False,
        follow_up_notes: str | None = None,
    ) -> DcrPostCallAnalysis:
        """Attach post-call analysis."""
        analysis = DcrPostCallAnalysis(
            dcr_visit_id=dcr_visit_id,
            call_outcome=call_outcome,
            doctor_feedback=doctor_feedback,
            prescription_commitment=prescription_commitment,
            next_visit_date=next_visit_date,
            follow_up_required=follow_up_required,
            follow_up_notes=follow_up_notes,
        )
        self.db.add(analysis)
        self.db.flush()
        return analysis

    def get_last_visit_for_customer(
        self,
        customer_type: str,
        customer_id: int,
        user_id: int | None = None,
        user_ids: list[int] | None = None,
    ) -> DcrVisit | None:
        """Latest SUBMITTED/APPROVED, non-deleted visit to one customer within the given user scope."""
        column = {
            "DOCTOR": DcrVisit.doctor_id,
            "CHEMIST": DcrVisit.chemist_id,
            "HOSPITAL": DcrVisit.hospital_id,
            "STOCKIST": DcrVisit.stockist_id,
        }[customer_type]
        query = self.db.query(DcrVisit).filter(
            column == customer_id,
            DcrVisit.deleted_at.is_(None),
            DcrVisit.status.in_(("SUBMITTED", "APPROVED")),
        )
        if user_id:
            query = query.filter(DcrVisit.user_id == user_id)
        if user_ids is not None:
            query = query.filter(DcrVisit.user_id.in_(user_ids))
        return (
            query.options(joinedload(DcrVisit.post_call_analysis), joinedload(DcrVisit.user))
            .order_by(DcrVisit.dcr_date.desc(), DcrVisit.call_time.desc(), DcrVisit.id.desc())
            .first()
        )

    def list_dcr_visits(
        self,
        user_id: int | None = None,
        dcr_date: date | None = None,
        customer_type: str | None = None,
        skip: int = 0,
        limit: int = 50,
        user_ids: list[int] | None = None,
        call_purpose: str | None = None,
        doctor_id: int | None = None,
        chemist_id: int | None = None,
        stockist_id: int | None = None,
        hospital_id: int | None = None,
    ) -> list[DcrVisit]:
        """List DCR visits with filters (soft-deleted visits are never listed)."""
        query = self.db.query(DcrVisit).filter(DcrVisit.deleted_at.is_(None))
        if doctor_id:
            query = query.filter(DcrVisit.doctor_id == doctor_id)
        if chemist_id:
            query = query.filter(DcrVisit.chemist_id == chemist_id)
        if stockist_id:
            query = query.filter(DcrVisit.stockist_id == stockist_id)
        if hospital_id:
            query = query.filter(DcrVisit.hospital_id == hospital_id)
        if user_id:
            query = query.filter(DcrVisit.user_id == user_id)
        if user_ids is not None:
            query = query.filter(DcrVisit.user_id.in_(user_ids))
        if dcr_date:
            query = query.filter(DcrVisit.dcr_date == dcr_date)
        if customer_type:
            query = query.filter(DcrVisit.customer_type == customer_type)
        if call_purpose:
            query = query.filter(DcrVisit.call_purpose == call_purpose)
        # Page the narrow id column first, then load the full rows without an ORDER BY. Sorting the wide
        # rows (they carry nvarchar(max) columns) made SQL Server wait ~25 s for a memory grant.
        ids = [
            row[0]
            for row in query.with_entities(DcrVisit.id)
            .order_by(DcrVisit.dcr_date.desc(), DcrVisit.call_time.desc(), DcrVisit.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        ]
        if not ids:
            return []
        rows = (
            self.db.query(DcrVisit)
            .options(*_visit_load_options(self.db))
            .filter(DcrVisit.id.in_(ids))
            .all()
        )
        position = {visit_id: i for i, visit_id in enumerate(ids)}
        return sorted(rows, key=lambda v: position[v.id])

    # 3. FOLLOW-UPS
    def create_follow_up(
        self,
        user_id: int,
        customer_type: str,
        due_date: date,
        title: str,
        doctor_id: int | None = None,
        chemist_id: int | None = None,
        hospital_id: int | None = None,
        stockist_id: int | None = None,
        dcr_visit_id: int | None = None,
        notes: str | None = None,
        priority: str = "MEDIUM",
        client_uuid: str | None = None,
    ) -> FollowUp:
        """Create follow-up reminder."""
        fu = FollowUp(
            user_id=user_id,
            customer_type=customer_type,
            doctor_id=doctor_id,
            chemist_id=chemist_id,
            hospital_id=hospital_id,
            stockist_id=stockist_id,
            dcr_visit_id=dcr_visit_id,
            due_date=due_date,
            title=title,
            notes=notes,
            priority=priority,
            status="PENDING",
            client_uuid=client_uuid or str(uuid.uuid4()),
        )
        self.db.add(fu)
        self.db.flush()
        return fu

    def list_follow_ups(
        self,
        user_id: int,
        status: str | None = None,
        overdue_only: bool = False,
        skip: int = 0,
        limit: int = 50,
    ) -> list[FollowUp]:
        """List follow-ups.

        Pages the narrow id column first, then loads the page's rows and their customers by separate ``IN (...)``
        queries (same approach as ``list_dcr_visits``). Joining the four customer tables, and through them area,
        territory and state, onto the sorted page made SQL Server wait ~25 s for a memory grant."""
        query = self.db.query(FollowUp).filter(FollowUp.user_id == user_id)
        if status:
            query = query.filter(FollowUp.status == status)
        if overdue_only:
            query = query.filter(FollowUp.due_date < date.today(), FollowUp.status == "PENDING")
        ids = [
            row[0]
            for row in query.with_entities(FollowUp.id)
            .order_by(FollowUp.due_date.asc(), FollowUp.id.asc())
            .offset(skip)
            .limit(limit)
            .all()
        ]
        if not ids:
            return []
        rows = (
            self.db.query(FollowUp)
            .options(
                # Only the customer's name is shown; skip each customer's area/territory/state joins.
                selectinload(FollowUp.doctor).options(
                    load_only(Doctor.full_name), lazyload(Doctor.area), lazyload(Doctor.territory)
                ),
                selectinload(FollowUp.chemist).options(
                    load_only(Chemist.shop_name), lazyload(Chemist.area), lazyload(Chemist.territory)
                ),
                selectinload(FollowUp.hospital).options(
                    load_only(Hospital.name), lazyload(Hospital.area), lazyload(Hospital.territory)
                ),
                selectinload(FollowUp.stockist).options(
                    load_only(Stockist.agency_name), lazyload(Stockist.area), lazyload(Stockist.territory)
                ),
            )
            .filter(FollowUp.id.in_(ids))
            .all()
        )
        position = {follow_up_id: i for i, follow_up_id in enumerate(ids)}
        return sorted(rows, key=lambda f: position[f.id])
