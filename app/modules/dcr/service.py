"""DCR business logic service."""

import io
import uuid
from datetime import date, datetime, timedelta

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from app.core.config import get_settings
from app.core.timezone import ist_today
from app.core.visibility import can_view_user, resolve_record_scope
from app.modules.attendance.repository import AttendanceRepository
from app.modules.customers.access import (
    CUSTOMER_KINDS,
    require_customer_access,
    require_customer_for_new_record,
)
from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.customers.service import haversine_distance_meters
from app.modules.dcr.counting import is_counted
from app.modules.dcr.models import DcrVisit, DcrVisitPhoto, FollowUp, PlannedVisit
from app.modules.dcr.photo_stamp import InvalidPhoto, photos_table_ready, stamp_visit_photo
from app.modules.dcr.repository import DcrRepository
from app.modules.dcr.schemas import (
    DcrDailySummary,
    DcrPostCallAnalysisResponse,
    DcrVisitCreate,
    DcrVisitResponse,
    FollowUpCreate,
    FollowUpResponse,
    LastVisitResponse,
    PlannedVisitCreate,
    PlannedVisitResponse,
    VisitPhotoSummary,
)
from app.modules.files.service import FileService
from app.modules.security.gps import GpsRiskEngine
from app.modules.security.guard import enforce_device_posture
from app.modules.settings.service import SettingsService
from app.modules.tourplan.enforcement import TourPlanEnforcement
from app.modules.users.models import User

settings = get_settings()


class DcrService:
    """Service handling DCR submission, server geofence verification,
    pre-call planning, and follow-ups.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = DcrRepository(db)
        self.attendance_repo = AttendanceRepository(db)

    # 1. PRE-CALL PLANNING
    def create_planned_visit(
        self, payload: PlannedVisitCreate, current_user: User
    ) -> PlannedVisitResponse:
        """Create planned call with idempotency check."""
        if payload.client_uuid:
            existing = self.repo.get_planned_visit_by_uuid(payload.client_uuid, current_user.id)
            if existing:
                return self._map_plan_response(existing)

        require_customer_for_new_record(
            self.db, current_user, payload.customer_type,
            doctor_id=payload.doctor_id, chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id, stockist_id=payload.stockist_id,
        )
        plan = self.repo.create_planned_visit(
            user_id=current_user.id,
            plan_date=payload.plan_date,
            customer_type=payload.customer_type,
            doctor_id=payload.doctor_id,
            chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id,
            stockist_id=payload.stockist_id,
            priority=payload.priority,
            visit_purpose=payload.visit_purpose,
            notes=payload.notes,
            client_uuid=payload.client_uuid or str(uuid.uuid4()),
        )
        self.db.commit()
        self.db.refresh(plan)
        return self._map_plan_response(plan)

    def list_planned_visits(
        self,
        current_user: User,
        plan_date: date | None = None,
        status: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[PlannedVisitResponse]:
        """List planned visits scoped to current user."""
        plans = self.repo.list_planned_visits(
            user_id=current_user.id,
            plan_date=plan_date,
            status=status,
            skip=skip,
            limit=limit,
        )
        return [self._map_plan_response(p) for p in plans]

    # 2. DCR SUBMISSION & GEOFENCE (P4-B-02 & P4-B-03)
    def submit_dcr_visit(self, payload: DcrVisitCreate, current_user: User) -> DcrVisitResponse:
        """Submit call report with server geofence verification and check-in validation."""
        # 1. Idempotency Check (BR-12)
        if payload.client_uuid:
            existing = self.repo.get_dcr_by_uuid(payload.client_uuid, current_user.id)
            if existing:
                return self._map_dcr_response(existing)

        # 1a. The customer must exist and be one the caller may use (MR: own; Manager: self + team; Admin: any),
        #     and an MR cannot choose the visit's date or time
        require_customer_for_new_record(
            self.db, current_user, payload.customer_type,
            doctor_id=payload.doctor_id, chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id, stockist_id=payload.stockist_id,
        )
        self._apply_server_time_rules(payload, current_user)
        self._validate_joint_manager(payload, current_user)

        # 1b. Device posture and GPS plausibility (evidence is stored even when the visit is refused)
        enforce_device_posture(self.db, current_user, "Visit submission")
        if payload.latitude is not None and payload.longitude is not None:
            mock_blocked = False
            if payload.is_mock_location:
                action = (
                    SettingsService(self.db)
                    .get_setting_value("gps.mock_location_action", "FLAG")
                    .upper()
                    .strip()
                )
                mock_blocked = action == "BLOCK"
            decision = GpsRiskEngine(self.db).evaluate(
                current_user,
                kind="VISIT",
                latitude=payload.latitude,
                longitude=payload.longitude,
                accuracy_m=payload.location_accuracy,
                mock_flag=payload.is_mock_location,
                client_timestamp=payload.location_timestamp,
                provider=payload.location_provider,
                mock_blocked_by_setting=mock_blocked,
                entity_type="DcrVisit",
            )
            self.db.commit()
            if decision.blocked:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Location could not be verified. Turn off mock/fake location apps and retry.",
                    headers={"X-Error-Code": "GPS_REJECTED"},
                )

        # 1c. Monthly Tour Plan: when enforcement is on the visit must follow today's approved plan (area, working day)
        TourPlanEnforcement(self.db).check_visit(current_user, payload)

        # 2. Check-in validation rule (BR-03)
        today_att = self.attendance_repo.get_by_date(current_user.id, payload.dcr_date)
        if not today_att or not today_att.check_in_time:
            # Auto-create attendance check-in if missing so MR is never blocked in field
            self.attendance_repo.create_check_in(
                user_id=current_user.id,
                target_date=payload.dcr_date,
                check_in_time=payload.call_time or datetime.utcnow(),
                latitude=payload.latitude or 0.0,
                longitude=payload.longitude or 0.0,
                remarks="Auto check-in on DCR submit",
            )

        # 3. Customer GPS lookup & Server Geofence calculation (BR-04, BR-05)
        cust_lat: float | None = None
        cust_lon: float | None = None
        settings_svc = SettingsService(self.db)
        radius = settings_svc.get_geofence_radius(payload.customer_type)

        if payload.doctor_id:
            doc = self.db.query(Doctor).filter(Doctor.id == payload.doctor_id).first()
            if doc:
                cust_lat, cust_lon = doc.latitude, doc.longitude
        elif payload.chemist_id:
            chm = self.db.query(Chemist).filter(Chemist.id == payload.chemist_id).first()
            if chm:
                cust_lat, cust_lon = chm.latitude, chm.longitude
        elif payload.hospital_id:
            hsp = self.db.query(Hospital).filter(Hospital.id == payload.hospital_id).first()
            if hsp:
                cust_lat, cust_lon = hsp.latitude, hsp.longitude
        elif payload.stockist_id:
            stk = self.db.query(Stockist).filter(Stockist.id == payload.stockist_id).first()
            if stk:
                cust_lat, cust_lon = stk.latitude, stk.longitude

        distance_meters: float | None = None
        is_verified = False

        if (
            payload.latitude is not None
            and payload.longitude is not None
            and cust_lat is not None
            and cust_lon is not None
        ):
            distance_meters = haversine_distance_meters(
                payload.latitude, payload.longitude, cust_lat, cust_lon
            )
            is_verified = distance_meters <= radius
        elif payload.latitude is not None and payload.longitude is not None:
            # Customer has no GPS coords registered; distance is 0 and verified
            distance_meters = 0.0
            is_verified = True

        # 3b. A planned visit is linked (and completed) only when this visit is that plan: otherwise it is saved as
        #     an unplanned visit and the plan stays open
        plan = self._matching_plan(payload, current_user)

        # 4. Create DCR Visit, tagged with the Monthly Tour Plan day / area (tagging never blocks the visit)
        plan_tags = TourPlanEnforcement(self.db).plan_tags(current_user, payload.dcr_date, payload)
        dcr = self.repo.create_dcr_visit(
            **plan_tags,
            user_id=current_user.id,
            dcr_date=payload.dcr_date,
            customer_type=payload.customer_type,
            doctor_id=payload.doctor_id,
            chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id,
            stockist_id=payload.stockist_id,
            planned_visit_id=plan.id if plan else None,
            visit_type=payload.visit_type,
            call_purpose=payload.call_purpose,
            joint_manager_id=payload.joint_manager_id,
            call_time=payload.call_time,
            call_duration_minutes=payload.call_duration_minutes,
            latitude=payload.latitude,
            longitude=payload.longitude,
            location_accuracy=payload.location_accuracy,
            distance_to_customer_meters=round(distance_meters, 1)
            if distance_meters is not None
            else None,
            is_geofence_verified=is_verified,
            geofence_radius_meters=radius,
            is_mock_location=payload.is_mock_location,
            remarks=payload.remarks,
            status="SUBMITTED",
            client_uuid=payload.client_uuid or str(uuid.uuid4()),
        )

        # 5. Post-Call Analysis (Feature 9)
        if payload.post_call_analysis:
            self.repo.add_post_call_analysis(
                dcr_visit_id=dcr.id,
                call_outcome=payload.post_call_analysis.call_outcome,
                doctor_feedback=payload.post_call_analysis.doctor_feedback,
                prescription_commitment=payload.post_call_analysis.prescription_commitment,
                next_visit_date=payload.post_call_analysis.next_visit_date,
                follow_up_required=payload.post_call_analysis.follow_up_required,
                follow_up_notes=payload.post_call_analysis.follow_up_notes,
            )

            # Auto-create follow-up task if requested (Feature 23)
            if payload.post_call_analysis.follow_up_required:
                due = payload.post_call_analysis.next_visit_date or (
                    payload.dcr_date + timedelta(days=7)
                )
                self.repo.create_follow_up(
                    user_id=current_user.id,
                    customer_type=payload.customer_type,
                    doctor_id=payload.doctor_id,
                    chemist_id=payload.chemist_id,
                    hospital_id=payload.hospital_id,
                    stockist_id=payload.stockist_id,
                    dcr_visit_id=dcr.id,
                    due_date=due,
                    title=f"Follow-up: {payload.remarks or 'Visit Follow-up'}",
                    notes=payload.post_call_analysis.follow_up_notes,
                )

        # 6. Complete linked planned visit
        if plan:
            plan.status = "COMPLETED"

        self.db.commit()
        self.db.refresh(dcr)
        return self._map_dcr_response(dcr)

    def list_dcr_visits(
        self,
        current_user: User,
        user_id: int | None = None,
        dcr_date: date | None = None,
        customer_type: str | None = None,
        skip: int = 0,
        limit: int = 50,
        call_purpose: str | None = None,
        doctor_id: int | None = None,
        chemist_id: int | None = None,
        stockist_id: int | None = None,
        hospital_id: int | None = None,
    ) -> list[DcrVisitResponse]:
        """List visits for user or across team with role-based scoping."""
        effective_user_id, allowed_ids = resolve_record_scope(self.db, current_user, user_id)

        visits = self.repo.list_dcr_visits(
            user_id=effective_user_id,
            dcr_date=dcr_date,
            customer_type=customer_type,
            skip=skip,
            limit=limit,
            user_ids=allowed_ids,
            call_purpose=call_purpose,
            doctor_id=doctor_id,
            chemist_id=chemist_id,
            stockist_id=stockist_id,
            hospital_id=hospital_id,
        )
        return [self._map_dcr_response(v) for v in visits]

    def get_dcr_visit_by_id(self, dcr_id: int, current_user: User) -> DcrVisitResponse:
        """Get DCR record by ID."""
        dcr = self.repo.get_dcr_visit_by_id(dcr_id)
        if not dcr:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"DCR visit #{dcr_id} not found",
            )
        # Same answer as "not found" so ids of other teams' visits cannot be probed
        if not can_view_user(self.db, current_user, dcr.user_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"DCR visit #{dcr_id} not found",
            )
        return self._map_dcr_response(dcr)

    # 2b. VISIT PHOTO
    async def attach_visit_photo(
        self,
        dcr_id: int,
        file: UploadFile,
        current_user: User,
        *,
        client_upload_uuid: str,
        captured_at: datetime | None,
        latitude: float | None,
        longitude: float | None,
        location_accuracy: float | None,
        address_text: str | None,
    ) -> DcrVisitResponse:
        """Store the photo of a visit (existing Files storage) and link it to that visit. One photo per visit.

        Only the MR who made the visit may add it, while it is still not deleted or rejected. A retry with the same
        ``client_upload_uuid`` returns the stored photo instead of adding a second one."""
        dcr = self.repo.get_dcr_visit_by_id(dcr_id)
        if not dcr or dcr.deleted_at is not None or dcr.user_id != current_user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"DCR visit #{dcr_id} not found")
        if not photos_table_ready(self.db):
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Visit photos are not enabled on this server yet (database update pending). The visit itself is saved.",
                headers={"X-Error-Code": "VISIT_PHOTOS_NOT_ENABLED"},
            )
        existing = dcr.photo
        if existing is not None:
            if existing.client_upload_uuid == client_upload_uuid:
                return self._map_dcr_response(dcr)  # a retry of the same upload
            raise HTTPException(status.HTTP_409_CONFLICT, "This visit already has a photo.")
        if dcr.status in ("REJECTED", "DRAFT"):
            raise HTTPException(status.HTTP_409_CONFLICT, f"A photo cannot be added to a {dcr.status.lower()} visit.")
        content = await file.read()
        if not content.startswith(b"\xff\xd8\xff"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The visit photo must be a JPEG image.")
        if len(content) > 10 * 1024 * 1024:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The visit photo is larger than 10 MB.")
        lat = latitude if latitude is not None else dcr.latitude
        lng = longitude if longitude is not None else dcr.longitude
        try:  # the GPS stamp (map, coordinates, address, time) is drawn into the saved picture itself
            stamped = stamp_visit_photo(
                content, latitude=lat, longitude=lng, address=address_text,
                accuracy=location_accuracy if latitude is not None else dcr.location_accuracy,
                captured_at=captured_at,
            )
        except InvalidPhoto as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        file = UploadFile(
            file=io.BytesIO(stamped), filename=f"visit-{dcr.id}.jpg", size=len(stamped),
            headers=Headers({"content-type": "image/jpeg"}),
        )
        record = await FileService(self.db).upload_file(file, uploaded_by_user_id=current_user.id, category="visit-photos")
        self.db.add(
            DcrVisitPhoto(
                dcr_visit_id=dcr.id,
                file_id=record.id,
                uploaded_by=current_user.id,
                client_upload_uuid=client_upload_uuid,
                captured_at=captured_at.replace(tzinfo=None) if captured_at else None,
                latitude=lat,
                longitude=lng,
                location_accuracy=location_accuracy,
                address_text=(address_text or None) and address_text[:500],
            )
        )
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, "This visit already has a photo.") from None
        self.db.refresh(dcr)
        return self._map_dcr_response(dcr)

    # 3. FOLLOW-UPS
    def create_follow_up(self, payload: FollowUpCreate, current_user: User) -> FollowUpResponse:
        """Manually schedule a customer follow-up."""
        require_customer_for_new_record(
            self.db, current_user, payload.customer_type,
            doctor_id=payload.doctor_id, chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id, stockist_id=payload.stockist_id,
        )
        if payload.dcr_visit_id is not None:
            visit = self.repo.get_dcr_visit_by_id(payload.dcr_visit_id)
            # same answer for "missing" and "someone else's", so visit ids cannot be probed
            if visit is None or visit.deleted_at is not None or not can_view_user(self.db, current_user, visit.user_id):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Visit not found")
        fu = self.repo.create_follow_up(
            user_id=current_user.id,
            customer_type=payload.customer_type,
            doctor_id=payload.doctor_id,
            chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id,
            stockist_id=payload.stockist_id,
            dcr_visit_id=payload.dcr_visit_id,
            due_date=payload.due_date,
            title=payload.title,
            notes=payload.notes,
            priority=payload.priority,
            client_uuid=payload.client_uuid or str(uuid.uuid4()),
        )
        self.db.commit()
        self.db.refresh(fu)
        return self._map_follow_up_response(fu)

    def list_follow_ups(
        self,
        current_user: User,
        status: str | None = None,
        overdue_only: bool = False,
        skip: int = 0,
        limit: int = 50,
    ) -> list[FollowUpResponse]:
        """List user's follow-ups."""
        items = self.repo.list_follow_ups(
            user_id=current_user.id,
            status=status,
            overdue_only=overdue_only,
            skip=skip,
            limit=limit,
        )
        return [self._map_follow_up_response(item) for item in items]

    def complete_follow_up(self, follow_up_id: int, current_user: User) -> FollowUpResponse:
        """Mark follow-up as completed."""
        fu = self.db.query(FollowUp).filter(FollowUp.id == follow_up_id).first()
        if not fu:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Follow-up not found",
            )
        role = current_user.role.code if current_user.role else ""
        if fu.user_id != current_user.id and role not in ("ADMIN", "ERP ADMIN"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This follow-up belongs to someone else.")
        fu.status = "COMPLETED"
        from datetime import datetime

        fu.completed_at = datetime.utcnow()
        self.db.commit()
        self.db.refresh(fu)
        return self._map_follow_up_response(fu)

    # 4. DAILY SUMMARY
    def get_daily_summary(self, current_user: User, target_date: date) -> DcrDailySummary:
        """Calculate daily KPI summary for MR."""
        visits = [
            v
            for v in self.repo.list_dcr_visits(user_id=current_user.id, dcr_date=target_date, limit=200)
            if is_counted(v)  # a rejected visit stays listed but is not a call
        ]
        plans = self.repo.list_planned_visits(
            user_id=current_user.id, plan_date=target_date, limit=200
        )

        doc_count = sum(1 for v in visits if v.customer_type == "DOCTOR")
        chm_count = sum(1 for v in visits if v.customer_type == "CHEMIST")
        hsp_count = sum(1 for v in visits if v.customer_type == "HOSPITAL")
        stk_count = sum(1 for v in visits if v.customer_type == "STOCKIST")
        verified_count = sum(1 for v in visits if v.is_geofence_verified)

        planned_count = len(plans)
        missed_count = sum(1 for p in plans if p.status == "MISSED")

        return DcrDailySummary(
            dcr_date=target_date,
            total_calls=len(visits),
            doctor_calls=doc_count,
            chemist_calls=chm_count,
            hospital_calls=hsp_count,
            stockist_calls=stk_count,
            geofence_verified_count=verified_count,
            planned_calls_count=planned_count,
            missed_calls_count=missed_count,
        )

    # MAPPING HELPERS
    def _map_plan_response(self, plan: PlannedVisit) -> PlannedVisitResponse:
        name = None
        if plan.doctor:
            name = plan.doctor.full_name
        elif plan.chemist:
            name = plan.chemist.shop_name
        elif plan.hospital:
            name = plan.hospital.name
        elif plan.stockist:
            name = plan.stockist.agency_name

        return PlannedVisitResponse(
            id=plan.id,
            user_id=plan.user_id,
            plan_date=plan.plan_date,
            customer_type=plan.customer_type,
            doctor_id=plan.doctor_id,
            chemist_id=plan.chemist_id,
            hospital_id=plan.hospital_id,
            stockist_id=plan.stockist_id,
            customer_name=name,
            priority=plan.priority,
            visit_purpose=plan.visit_purpose,
            status=plan.status,
            notes=plan.notes,
            client_uuid=plan.client_uuid,
            user_name=plan.user.full_name if plan.user else None,
            employee_code=plan.user.employee_code if plan.user else None,
            created_at=plan.created_at,
        )

    def _matching_plan(self, payload: DcrVisitCreate, current_user: User) -> PlannedVisit | None:
        """The planned visit this visit fulfils, or None.

        It must be the caller's own, still open (PLANNED, not deleted), for the visit's date, and for the very same
        customer. The app keeps the plan id when the MR switches to another doctor on the visit screen; such a visit
        must not complete the plan of a customer nobody visited."""
        if not payload.planned_visit_id:
            return None
        plan = self.repo.get_planned_visit_by_id(payload.planned_visit_id)
        if (
            plan is None
            or plan.user_id != current_user.id
            or plan.deleted_at is not None
            or plan.status != "PLANNED"
            or plan.plan_date != payload.dcr_date
            or plan.customer_type != payload.customer_type
        ):
            return None
        same_customer = (
            plan.doctor_id == payload.doctor_id
            and plan.chemist_id == payload.chemist_id
            and plan.hospital_id == payload.hospital_id
            and plan.stockist_id == payload.stockist_id
        )
        return plan if same_customer else None

    # Working With (joint call) ------------------------------------------------------------------------------
    def _validate_joint_manager(self, payload: DcrVisitCreate, current_user: User) -> None:
        """An MR may only record a joint call with their own assigned Manager (active Manager–MR link).

        Other roles may name any active user. Without this check any user id was accepted."""
        if payload.joint_manager_id is None:
            if payload.visit_type == "JOINT_WITH_MANAGER":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="A joint visit needs the Working With manager.",
                )
            return
        # Only a Group Call can be joined by the Manager; Regular and Reminder calls are made alone.
        if payload.call_purpose != "GROUP" or payload.visit_type != "JOINT_WITH_MANAGER":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Working With (Manager) can only be recorded on a Group Call.",
                headers={"X-Error-Code": "WORKING_WITH_GROUP_ONLY"},
            )
        role = current_user.role.code if current_user.role else ""
        if role == "MR":
            # Imported here: hierarchy.service pulls in request dependencies not needed elsewhere in this module.
            from app.modules.hierarchy.service import HierarchyService

            manager = HierarchyService(self.db).assigned_manager(current_user)
            if manager is None or manager.id != payload.joint_manager_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Working With must be your assigned manager. Refresh the visit screen and try again.",
                )
            return
        joint = self.db.get(User, payload.joint_manager_id)
        if joint is None or not joint.is_active or joint.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The Working With user was not found or is inactive.",
            )

    # Time guard for visit submission ------------------------------------------------------------------------
    def _apply_server_time_rules(self, payload: DcrVisitCreate, current_user: User) -> None:
        """An MR records a visit as it happens: the server clock decides the time, and the date must be today (IST).

        Admin entries keep the supplied values (data corrections). The mobile app has no offline queue, so a
        legitimate MR submission is always for the current moment.
        """
        role = current_user.role.code if current_user.role else ""
        if role not in ("MR", "MANAGER"):
            return
        # "Today" is the calendar date of the server clock in IST; the UTC / server-local date is accepted as well so
        # a call made around midnight (or in a differently configured environment) is not refused for a time-zone reason.
        if payload.dcr_date not in {ist_today(), datetime.utcnow().date(), date.today()}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A visit can only be recorded for today's date.",
                headers={"X-Error-Code": "VISIT_DATE_NOT_TODAY"},
            )
        payload.call_time = datetime.utcnow()

    # Last visit ----------------------------------------------------------------------------------------------
    def get_last_visit(self, current_user: User, customer_type: str, customer_id: int) -> LastVisitResponse:
        """Most recent valid visit to a customer that the caller is allowed to see (MR own, Manager team, Admin all)."""
        ctype = customer_type.strip().upper()
        if ctype not in CUSTOMER_KINDS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="customer_type must be DOCTOR, CHEMIST, HOSPITAL or STOCKIST.",
            )
        # Same visibility rule as the customer APIs: only customers the caller created (Manager: + their team).
        # Reading the last visit does not need the customer to be active.
        require_customer_access(self.db, current_user, ctype, customer_id, for_new_work=False)

        effective_user_id, allowed_ids = resolve_record_scope(self.db, current_user, None)
        visit = self.repo.get_last_visit_for_customer(ctype, customer_id, effective_user_id, allowed_ids)
        if visit is None:
            return LastVisitResponse(has_previous_visit=False)
        role = current_user.role.code if current_user.role else ""
        return LastVisitResponse(
            has_previous_visit=True,
            visit_id=visit.id,
            customer_type=ctype,
            customer_id=customer_id,
            dcr_date=visit.dcr_date,
            call_time=visit.call_time,
            status=visit.status,
            call_purpose=visit.call_purpose,
            remarks=visit.remarks,
            call_outcome=visit.post_call_analysis.call_outcome if visit.post_call_analysis else None,
            is_geofence_verified=visit.is_geofence_verified,
            visited_by=visit.user.full_name if role != "MR" and visit.user else None,
        )

    def _map_dcr_response(self, dcr: DcrVisit) -> DcrVisitResponse:
        name = None
        owner_name = None
        city = None
        area = None
        address = None
        if dcr.doctor:
            name = dcr.doctor.full_name
            city = getattr(dcr.doctor, "city_name", None) or getattr(dcr.doctor, "city", None)
            area = getattr(dcr.doctor, "area_name", None) or (dcr.doctor.area.name if getattr(dcr.doctor, "area", None) else None)
            address = getattr(dcr.doctor, "address", None)
        elif dcr.chemist:
            name = dcr.chemist.shop_name
            owner_name = getattr(dcr.chemist, "contact_person", None)
            city = getattr(dcr.chemist, "city_name", None) or getattr(dcr.chemist, "city", None)
            area = getattr(dcr.chemist, "area_name", None) or (dcr.chemist.area.name if getattr(dcr.chemist, "area", None) else None)
            address = getattr(dcr.chemist, "address", None)
        elif dcr.hospital:
            name = dcr.hospital.name
            city = getattr(dcr.hospital, "city_name", None) or getattr(dcr.hospital, "city", None)
            area = getattr(dcr.hospital, "area_name", None) or (dcr.hospital.area.name if getattr(dcr.hospital, "area", None) else None)
            address = getattr(dcr.hospital, "address", None)
        elif dcr.stockist:
            name = dcr.stockist.agency_name
            owner_name = getattr(dcr.stockist, "contact_person", None)
            city = getattr(dcr.stockist, "city_name", None) or getattr(dcr.stockist, "city", None)
            area = getattr(dcr.stockist, "area_name", None) or (dcr.stockist.area.name if getattr(dcr.stockist, "area", None) else None)
            address = getattr(dcr.stockist, "address", None)

        post_call = None
        if dcr.post_call_analysis:
            post_call = DcrPostCallAnalysisResponse.model_validate(dcr.post_call_analysis)


        return DcrVisitResponse(
            id=dcr.id,
            user_id=dcr.user_id,
            dcr_date=dcr.dcr_date,
            customer_type=dcr.customer_type,
            doctor_id=dcr.doctor_id,
            chemist_id=dcr.chemist_id,
            hospital_id=dcr.hospital_id,
            stockist_id=dcr.stockist_id,
            customer_name=name,
            owner_name=owner_name,
            city=city,
            area=area,
            address=address,
            planned_visit_id=dcr.planned_visit_id,
            visit_type=dcr.visit_type,
            call_purpose=dcr.call_purpose,
            joint_manager_id=dcr.joint_manager_id,
            call_time=dcr.call_time,
            call_duration_minutes=dcr.call_duration_minutes,
            latitude=dcr.latitude,
            longitude=dcr.longitude,
            location_accuracy=dcr.location_accuracy,
            distance_to_customer_meters=dcr.distance_to_customer_meters,
            is_geofence_verified=dcr.is_geofence_verified,
            geofence_radius_meters=dcr.geofence_radius_meters,
            is_mock_location=dcr.is_mock_location,
            remarks=dcr.remarks,
            status=dcr.status,
            client_uuid=dcr.client_uuid,
            user_name=dcr.user.full_name if dcr.user else None,
            employee_code=dcr.user.employee_code if dcr.user else None,
            created_at=dcr.created_at,
            post_call_analysis=post_call,
            photo=self._photo_summary(dcr.photo) if photos_table_ready(self.db) else None,
        )

    @staticmethod
    def _photo_summary(photo: DcrVisitPhoto | None) -> VisitPhotoSummary | None:
        if photo is None:
            return None
        return VisitPhotoSummary(
            file_id=photo.file_id,
            file_url=f"{get_settings().API_V1_PREFIX}/files/{photo.file_id}/download",
            captured_at=photo.captured_at,
            latitude=photo.latitude,
            longitude=photo.longitude,
            location_accuracy=photo.location_accuracy,
            address_text=photo.address_text,
        )

    def _map_follow_up_response(self, fu: FollowUp) -> FollowUpResponse:
        name = None
        if fu.doctor:
            name = fu.doctor.full_name
        elif fu.chemist:
            name = fu.chemist.shop_name
        elif fu.hospital:
            name = fu.hospital.name
        elif fu.stockist:
            name = fu.stockist.agency_name

        return FollowUpResponse(
            id=fu.id,
            user_id=fu.user_id,
            customer_type=fu.customer_type,
            doctor_id=fu.doctor_id,
            chemist_id=fu.chemist_id,
            hospital_id=fu.hospital_id,
            stockist_id=fu.stockist_id,
            customer_name=name,
            dcr_visit_id=fu.dcr_visit_id,
            due_date=fu.due_date,
            title=fu.title,
            notes=fu.notes,
            priority=fu.priority,
            status=fu.status,
            completed_at=fu.completed_at,
            client_uuid=fu.client_uuid,
            created_at=fu.created_at,
        )
