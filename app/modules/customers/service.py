"""Customer service layer with Haversine distance, scoping, and batch import."""

import csv
import io
import math

from fastapi import HTTPException, status
from sqlalchemy import and_, not_, or_
from sqlalchemy.orm import Session, lazyload, load_only

from app.core.config import get_settings
from app.modules.customers.assignments import CustomerAssignmentService
from app.modules.customers.models import (
    Chemist,
    Doctor,
    Hospital,
    Stockist,
)
from app.modules.customers.naming import doctor_display_name
from app.modules.customers.repository import CustomerRepository
from app.modules.customers.schemas import (
    ChemistCreate,
    ChemistResponse,
    ChemistUpdate,
    DoctorCreate,
    DoctorResponse,
    DoctorUpdate,
    HospitalCreate,
    HospitalDoctorMapRequest,
    HospitalResponse,
    HospitalSummary,
    HospitalUpdate,
    ImportReportResponse,
    ImportRowError,
    NearbyCustomerItem,
    StockistCreate,
    StockistResponse,
    StockistUpdate,
)
from app.modules.customers.scope import CustomerScope, in_scope, scope_filter, scope_for_user
from app.modules.masters.models import Area
from app.modules.notifications.events import customers_imported
from app.modules.settings.service import SettingsService
from app.modules.territories.models import Territory
from app.modules.territories.repository import TerritoryRepository
from app.modules.users.models import User


def haversine_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance between two GPS coordinates in meters."""
    radius_earth_m = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return radius_earth_m * c


_EARTH_RADIUS_M = 6371000.0
# Widen the box slightly so floating-point rounding can never drop a row the exact distance check keeps.
_BOX_MARGIN = 1.01
_BOX_EPSILON_DEG = 1e-6


def nearby_bounding_box(
    latitude: float, longitude: float, radius_meters: float
) -> tuple[float, float, float | None, float | None] | None:
    """Lat/long box that contains every point within ``radius_meters`` (great-circle) of the centre.

    Returns ``(min_lat, max_lat, min_lon, max_lon)``; the longitude bounds are ``None`` when the circle
    reaches a pole or crosses the 180th meridian (latitude-only box). Returns ``None`` (no box: scan all)
    when the centre is not a valid coordinate. The box only pre-filters; the Haversine check still decides.

    Why it is a superset: for stored points with valid latitudes the Haversine distance is at least
    ``R * |delta latitude|``, and the largest longitude offset of a point within angular distance ``d`` of
    latitude ``phi`` is ``asin(sin d / cos phi)`` (when ``|phi| + d < 90 degrees``).
    """
    if not all(math.isfinite(v) for v in (latitude, longitude, radius_meters)):
        return None
    if abs(latitude) > 90 or abs(longitude) > 180 or radius_meters < 0:
        return None
    ang = radius_meters / _EARTH_RADIUS_M  # angular radius (radians)
    dlat = math.degrees(ang) * _BOX_MARGIN + _BOX_EPSILON_DEG
    min_lat, max_lat = latitude - dlat, latitude + dlat
    phi = math.radians(abs(latitude))
    if phi + ang >= math.pi / 2:
        return min_lat, max_lat, None, None
    dlon = math.degrees(math.asin(min(1.0, math.sin(ang) / math.cos(phi)))) * _BOX_MARGIN + _BOX_EPSILON_DEG
    min_lon, max_lon = longitude - dlon, longitude + dlon
    if min_lon < -180 or max_lon > 180:
        return min_lat, max_lat, None, None
    return min_lat, max_lat, min_lon, max_lon


def _box_conditions(model: type, box: tuple[float, float, float | None, float | None] | None) -> list:
    """SQL pre-filter for ``nearby_bounding_box``. Rows whose stored coordinates are out of the valid range
    (where the box reasoning does not hold) are always passed through to the exact distance check."""
    if box is None:
        return []
    min_lat, max_lat, min_lon, max_lon = box
    inside = [model.latitude.between(min_lat, max_lat)]
    if min_lon is not None:
        inside.append(model.longitude.between(min_lon, max_lon))
    valid = and_(model.latitude.between(-90, 90), model.longitude.between(-180, 180))
    return [or_(and_(*inside), not_(valid))]


def _scope_conditions(model: type, scope: CustomerScope | None) -> list:
    """``scope_filter`` as a list, for splatting into ``.filter(...)`` (empty = no limit)."""
    clause = scope_filter(model, scope)
    return [] if clause is None else [clause]


class CustomerService:
    """Business service for Doctors, Hospitals, Chemists, Stockists, and Nearby queries."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = CustomerRepository(db)
        self.territory_repo = TerritoryRepository(db)
        self.settings = get_settings()

    # LOCATION CHECKS (territory / area on create and update)
    def _validate_location(self, territory_id: int | None, area_id: int | None, current_user: User) -> None:
        """Reject an unknown or unauthorised territory/area instead of letting the database fail with a 500.

        * unknown area / territory                      -> 422
        * Admin                                          -> any existing territory
        * MR / Manager                                   -> only a territory currently assigned to themselves, else 403
        """
        if area_id is not None:
            area = self.db.get(Area, area_id)
            if area is None or area.is_deleted:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Area #{area_id} does not exist."
                )
        if territory_id is None:
            return
        territory = self.db.get(Territory, territory_id)
        if territory is None or territory.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Territory #{territory_id} does not exist."
            )
        role = current_user.role.code if current_user.role else ""
        if role in ("ADMIN", "ERP ADMIN"):
            return
        own = {t.id for t in self.territory_repo.get_user_territories(current_user.id)}
        if territory_id not in own:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only use a territory that is assigned to you.",
            )

    # DOCTORS
    def list_doctors(
        self,
        current_user: User,
        search: str | None = None,
        specialization: str | None = None,
        category: str | None = None,
        active_only: bool = True,
        skip: int = 0,
        limit: int = 50,
    ) -> list[DoctorResponse]:
        """List doctors respecting territory scoping."""
        doctors = self.repo.list_doctors(
            scope_clause=scope_filter(Doctor, scope_for_user(self.db, current_user)),
            search=search,
            specialization=specialization,
            category=category,
            active_only=active_only,
            skip=skip,
            limit=limit,
        )
        return [self.to_doctor_response(d) for d in doctors]

    def get_doctor_by_id(self, doctor_id: int, current_user: User) -> DoctorResponse:
        """Get doctor details."""
        doc = self.repo.get_doctor_by_id(doctor_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Doctor with ID {doctor_id} not found",
            )
        if not in_scope(doc, scope_for_user(self.db, current_user)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Doctor is outside your assigned territory scope",
            )
        return self.to_doctor_response(doc)

    def create_doctor(self, payload: DoctorCreate, current_user: User) -> DoctorResponse:
        """Create new doctor."""
        self._validate_location(payload.territory_id, payload.area_id, current_user)
        doc = self.repo.create_doctor(
            full_name=payload.full_name,
            qualification=payload.qualification,
            specialization=payload.specialization,
            category=payload.category,
            phone=payload.phone,
            email=payload.email,
            clinic_name=payload.clinic_name,
            address=payload.address,
            area_id=payload.area_id,
            territory_id=payload.territory_id,
            pincode=payload.pincode,
            latitude=payload.latitude,
            longitude=payload.longitude,
            date_of_birth=payload.date_of_birth,
            anniversary_date=payload.anniversary_date,
            created_by_user_id=current_user.id,
        )
        assignments = CustomerAssignmentService(self.db)
        assignments.auto_assign_on_create("DOCTOR", doc, current_user)  # D1
        assignments.notify_created("DOCTOR", doc, current_user)
        self.db.commit()
        self.db.refresh(doc)
        return self.to_doctor_response(doc)

    def update_doctor(
        self, doctor_id: int, payload: DoctorUpdate, current_user: User
    ) -> DoctorResponse:
        """Update doctor."""
        doc = self.repo.get_doctor_by_id(doctor_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Doctor with ID {doctor_id} not found",
            )
        changes = payload.model_dump(exclude_unset=True)
        self._validate_location(changes.get("territory_id"), changes.get("area_id"), current_user)
        for key, value in changes.items():
            setattr(doc, key, value)
        doc.updated_by = current_user.id
        self.db.commit()
        self.db.refresh(doc)
        return self.to_doctor_response(doc)

    def to_doctor_response(self, doc: Doctor) -> DoctorResponse:
        """Convert Doctor model to DoctorResponse with hospital mappings."""
        hospitals = [
            HospitalSummary(
                hospital_id=hd.hospital.id,
                hospital_name=hd.hospital.name,
                department=hd.department,
                visiting_hours=hd.visiting_hours,
                is_primary=hd.is_primary,
            )
            for hd in doc.hospital_doctors
            if hd.hospital
        ]
        area_name = None
        city_name = None
        if doc.area:
            area_name = doc.area.name
            if doc.area.city:
                city_name = doc.area.city.name
        if not area_name and doc.territory:
            area_name = doc.territory.name
        if not city_name and doc.territory:
            city_name = doc.territory.headquarters or "Mumbai"

        return DoctorResponse(
            id=doc.id,
            code=doc.code,
            full_name=doc.full_name,
            name=doc.full_name,
            area_name=area_name or "—",
            city_name=city_name or "Mumbai",
            qualification=doc.qualification,
            specialization=doc.specialization,
            category=doc.category,
            phone=doc.phone,
            email=doc.email,
            clinic_name=doc.clinic_name,
            address=doc.address,
            area_id=doc.area_id,
            territory_id=doc.territory_id,
            pincode=doc.pincode,
            latitude=doc.latitude,
            longitude=doc.longitude,
            date_of_birth=doc.date_of_birth,
            anniversary_date=doc.anniversary_date,
            is_active=doc.is_active,
            hospitals=hospitals,
            created_at=doc.created_at,
        )

    def to_hospital_response(self, hsp: Hospital) -> HospitalResponse:
        area_name = None
        city_name = None
        if hsp.area:
            area_name = hsp.area.name
            if hsp.area.city:
                city_name = hsp.area.city.name
        if not area_name and hsp.territory:
            area_name = hsp.territory.name
        if not city_name and hsp.territory:
            city_name = hsp.territory.headquarters or "Mumbai"

        return HospitalResponse(
            id=hsp.id,
            name=hsp.name,
            code=hsp.code,
            type=hsp.type,
            area_name=area_name or "—",
            city_name=city_name or "Mumbai",
            contact_person=hsp.contact_person,
            phone=hsp.phone,
            email=hsp.email,
            address=hsp.address,
            area_id=hsp.area_id,
            territory_id=hsp.territory_id,
            pincode=hsp.pincode,
            latitude=hsp.latitude,
            longitude=hsp.longitude,
            bed_count=hsp.bed_count,
            is_active=hsp.is_active,
            created_at=hsp.created_at,
        )

    def to_chemist_response(self, chm: Chemist) -> ChemistResponse:
        area_name = None
        city_name = None
        if chm.area:
            area_name = chm.area.name
            if chm.area.city:
                city_name = chm.area.city.name
        if not area_name and chm.territory:
            area_name = chm.territory.name
        if not city_name and chm.territory:
            city_name = chm.territory.headquarters or "Mumbai"

        return ChemistResponse(
            id=chm.id,
            code=chm.code,
            shop_name=chm.shop_name,
            name=chm.shop_name,
            area_name=area_name or "—",
            city_name=city_name or "Mumbai",
            contact_person=chm.contact_person,
            phone=chm.phone,
            email=chm.email,
            dl_number=chm.dl_number,
            gstin=chm.gstin,
            address=chm.address,
            area_id=chm.area_id,
            territory_id=chm.territory_id,
            pincode=chm.pincode,
            latitude=chm.latitude,
            longitude=chm.longitude,
            is_active=chm.is_active,
            created_at=chm.created_at,
        )

    def to_stockist_response(self, stk: Stockist) -> StockistResponse:
        area_name = None
        city_name = None
        if stk.area:
            area_name = stk.area.name
            if stk.area.city:
                city_name = stk.area.city.name
        if not area_name and stk.territory:
            area_name = stk.territory.name
        if not city_name and stk.territory:
            city_name = stk.territory.headquarters or "Mumbai"

        return StockistResponse(
            id=stk.id,
            code=stk.code,
            agency_name=stk.agency_name,
            name=stk.agency_name,
            area_name=area_name or "—",
            city_name=city_name or "Mumbai",
            contact_person=stk.contact_person,
            phone=stk.phone,
            email=stk.email,
            dl_number=stk.dl_number,
            gstin=stk.gstin,
            address=stk.address,
            area_id=stk.area_id,
            territory_id=stk.territory_id,
            pincode=stk.pincode,
            latitude=stk.latitude,
            longitude=stk.longitude,
            credit_days=stk.credit_days,
            is_active=stk.is_active,
            created_at=stk.created_at,
        )

    # HOSPITALS
    def list_hospitals(
        self,
        current_user: User,
        search: str | None = None,
        hospital_type: str | None = None,
        active_only: bool = True,
        skip: int = 0,
        limit: int = 50,
    ) -> list[HospitalResponse]:
        """List hospitals."""
        hospitals = self.repo.list_hospitals(
            scope_clause=scope_filter(Hospital, scope_for_user(self.db, current_user)),
            search=search,
            hospital_type=hospital_type,
            active_only=active_only,
            skip=skip,
            limit=limit,
        )
        return [self.to_hospital_response(h) for h in hospitals]

    def create_hospital(self, payload: HospitalCreate, current_user: User) -> HospitalResponse:
        """Create new hospital."""
        self._validate_location(payload.territory_id, payload.area_id, current_user)
        hsp = self.repo.create_hospital(
            name=payload.name,
            hospital_type=payload.type,
            contact_person=payload.contact_person,
            phone=payload.phone,
            email=payload.email,
            address=payload.address,
            area_id=payload.area_id,
            territory_id=payload.territory_id,
            pincode=payload.pincode,
            latitude=payload.latitude,
            longitude=payload.longitude,
            bed_count=payload.bed_count,
            created_by_user_id=current_user.id,
        )
        self.db.commit()
        self.db.refresh(hsp)
        return self.to_hospital_response(hsp)

    def map_doctor_to_hospital(
        self, payload: HospitalDoctorMapRequest, current_user: User
    ) -> dict[str, str]:
        """Map a doctor to a hospital."""
        self.repo.map_doctor_to_hospital(
            hospital_id=payload.hospital_id,
            doctor_id=payload.doctor_id,
            department=payload.department,
            visiting_hours=payload.visiting_hours,
            is_primary=payload.is_primary,
        )
        self.db.commit()
        return {"message": "Doctor mapped to hospital successfully"}

    def get_hospital_by_id(self, hospital_id: int, current_user: User) -> HospitalResponse:
        """Get hospital by ID with territory scoping."""
        hsp = self.repo.get_hospital_by_id(hospital_id)
        if not hsp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Hospital with ID {hospital_id} not found",
            )
        if not in_scope(hsp, scope_for_user(self.db, current_user)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Hospital is outside your assigned territory scope",
            )
        return self.to_hospital_response(hsp)

    def update_hospital(
        self, hospital_id: int, payload: HospitalUpdate, current_user: User
    ) -> HospitalResponse:
        """Update hospital details."""
        hsp = self.repo.get_hospital_by_id(hospital_id)
        if not hsp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Hospital with ID {hospital_id} not found",
            )
        changes = payload.model_dump(exclude_unset=True)
        self._validate_location(changes.get("territory_id"), changes.get("area_id"), current_user)
        for key, value in changes.items():
            setattr(hsp, key, value)
        hsp.updated_by = current_user.id
        self.db.commit()
        self.db.refresh(hsp)
        return self.to_hospital_response(hsp)

    # CHEMISTS
    def list_chemists(
        self,
        current_user: User,
        search: str | None = None,
        active_only: bool = True,
        skip: int = 0,
        limit: int = 50,
    ) -> list[ChemistResponse]:
        """List chemists."""
        chemists = self.repo.list_chemists(
            scope_clause=scope_filter(Chemist, scope_for_user(self.db, current_user)),
            search=search,
            active_only=active_only,
            skip=skip,
            limit=limit,
        )
        return [self.to_chemist_response(c) for c in chemists]

    def create_chemist(self, payload: ChemistCreate, current_user: User) -> ChemistResponse:
        """Create chemist."""
        self._validate_location(payload.territory_id, payload.area_id, current_user)
        chm = self.repo.create_chemist(
            shop_name=payload.shop_name,
            contact_person=payload.contact_person,
            phone=payload.phone,
            email=payload.email,
            dl_number=payload.dl_number,
            gstin=payload.gstin,
            address=payload.address,
            area_id=payload.area_id,
            territory_id=payload.territory_id,
            pincode=payload.pincode,
            latitude=payload.latitude,
            longitude=payload.longitude,
            created_by_user_id=current_user.id,
        )
        assignments = CustomerAssignmentService(self.db)
        assignments.auto_assign_on_create("CHEMIST", chm, current_user)  # D1
        assignments.notify_created("CHEMIST", chm, current_user)
        self.db.commit()
        self.db.refresh(chm)
        return self.to_chemist_response(chm)

    def get_chemist_by_id(self, chemist_id: int, current_user: User) -> ChemistResponse:
        """Get chemist by ID with territory scoping."""
        chm = self.repo.get_chemist_by_id(chemist_id)
        if not chm:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chemist with ID {chemist_id} not found",
            )
        if not in_scope(chm, scope_for_user(self.db, current_user)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Chemist is outside your assigned territory scope",
            )
        return self.to_chemist_response(chm)

    def update_chemist(
        self, chemist_id: int, payload: ChemistUpdate, current_user: User
    ) -> ChemistResponse:
        """Update chemist details."""
        chm = self.repo.get_chemist_by_id(chemist_id)
        if not chm:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chemist with ID {chemist_id} not found",
            )
        changes = payload.model_dump(exclude_unset=True)
        self._validate_location(changes.get("territory_id"), changes.get("area_id"), current_user)
        for key, value in changes.items():
            setattr(chm, key, value)
        chm.updated_by = current_user.id
        self.db.commit()
        self.db.refresh(chm)
        return self.to_chemist_response(chm)

    # STOCKISTS
    def list_stockists(
        self,
        current_user: User,
        search: str | None = None,
        active_only: bool = True,
        skip: int = 0,
        limit: int = 50,
    ) -> list[StockistResponse]:
        """List stockists."""
        stockists = self.repo.list_stockists(
            scope_clause=scope_filter(Stockist, scope_for_user(self.db, current_user)),
            search=search,
            active_only=active_only,
            skip=skip,
            limit=limit,
        )
        return [self.to_stockist_response(s) for s in stockists]

    def create_stockist(self, payload: StockistCreate, current_user: User) -> StockistResponse:
        """Create stockist."""
        self._validate_location(payload.territory_id, payload.area_id, current_user)
        stk = self.repo.create_stockist(
            agency_name=payload.agency_name,
            contact_person=payload.contact_person,
            phone=payload.phone,
            email=payload.email,
            dl_number=payload.dl_number,
            gstin=payload.gstin,
            address=payload.address,
            area_id=payload.area_id,
            territory_id=payload.territory_id,
            pincode=payload.pincode,
            latitude=payload.latitude,
            longitude=payload.longitude,
            credit_days=payload.credit_days,
            created_by_user_id=current_user.id,
        )
        assignments = CustomerAssignmentService(self.db)
        assignments.auto_assign_on_create("STOCKIST", stk, current_user)  # D1
        assignments.notify_created("STOCKIST", stk, current_user)
        self.db.commit()
        self.db.refresh(stk)
        return self.to_stockist_response(stk)

    def get_stockist_by_id(self, stockist_id: int, current_user: User) -> StockistResponse:
        """Get stockist by ID with territory scoping."""
        stk = self.repo.get_stockist_by_id(stockist_id)
        if not stk:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Stockist with ID {stockist_id} not found",
            )
        if not in_scope(stk, scope_for_user(self.db, current_user)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Stockist is outside your assigned territory scope",
            )
        return self.to_stockist_response(stk)

    def update_stockist(
        self, stockist_id: int, payload: StockistUpdate, current_user: User
    ) -> StockistResponse:
        """Update stockist details."""
        stk = self.repo.get_stockist_by_id(stockist_id)
        if not stk:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Stockist with ID {stockist_id} not found",
            )
        changes = payload.model_dump(exclude_unset=True)
        self._validate_location(changes.get("territory_id"), changes.get("area_id"), current_user)
        for key, value in changes.items():
            setattr(stk, key, value)
        stk.updated_by = current_user.id
        self.db.commit()
        self.db.refresh(stk)
        return self.to_stockist_response(stk)

    # NEARBY CUSTOMERS (P2-B-05)
    def get_nearby_customers(
        self,
        latitude: float,
        longitude: float,
        radius_meters: float = 2000.0,
        current_user: User | None = None,
    ) -> list[NearbyCustomerItem]:
        """Find doctors, chemists, stockists, and hospitals within radius_meters."""
        results: list[NearbyCustomerItem] = []
        # Same visibility as the customer lists: nearby must not reveal customers outside the caller's scope.
        scope = scope_for_user(self.db, current_user) if current_user is not None else None
        settings_svc = SettingsService(self.db)
        doc_radius = settings_svc.get_geofence_radius("DOCTOR")
        chm_radius = settings_svc.get_geofence_radius("CHEMIST")
        # SQL pre-filter to a box around the circle (only the columns the response needs are loaded);
        # the exact Haversine check below still decides which rows are returned.
        box = nearby_bounding_box(latitude, longitude, radius_meters)

        # 1. Doctors
        doctors = (
            self.db.query(Doctor)
            .options(load_only(Doctor.id, Doctor.full_name, Doctor.specialization, Doctor.category, Doctor.clinic_name, Doctor.address, Doctor.phone, Doctor.latitude, Doctor.longitude), lazyload("*"))
            .filter(
                Doctor.is_active == True,  # noqa: E712
                Doctor.is_deleted == False,  # noqa: E712
                Doctor.latitude.isnot(None),
                Doctor.longitude.isnot(None),
                *_box_conditions(Doctor, box),
                *_scope_conditions(Doctor, scope),
            )
            .all()
        )
        for d in doctors:
            if d.latitude is not None and d.longitude is not None:
                dist = haversine_distance_meters(latitude, longitude, d.latitude, d.longitude)
                if dist <= radius_meters:
                    results.append(
                        NearbyCustomerItem(
                            id=d.id,
                            customer_type="DOCTOR",
                            name=doctor_display_name(d.full_name),
                            category_or_type=d.specialization or d.category,
                            address=d.clinic_name or d.address,
                            phone=d.phone,
                            latitude=d.latitude,
                            longitude=d.longitude,
                            distance_meters=round(dist, 1),
                            in_geofence=dist <= doc_radius,
                        )
                    )

        # 2. Chemists
        chemists = (
            self.db.query(Chemist)
            .options(load_only(Chemist.id, Chemist.shop_name, Chemist.address, Chemist.phone, Chemist.latitude, Chemist.longitude), lazyload("*"))
            .filter(
                Chemist.is_active == True,  # noqa: E712
                Chemist.is_deleted == False,  # noqa: E712
                Chemist.latitude.isnot(None),
                Chemist.longitude.isnot(None),
                *_box_conditions(Chemist, box),
                *_scope_conditions(Chemist, scope),
            )
            .all()
        )
        for c in chemists:
            if c.latitude is not None and c.longitude is not None:
                dist = haversine_distance_meters(latitude, longitude, c.latitude, c.longitude)
                if dist <= radius_meters:
                    results.append(
                        NearbyCustomerItem(
                            id=c.id,
                            customer_type="CHEMIST",
                            name=c.shop_name,
                            category_or_type="Chemist",
                            address=c.address,
                            phone=c.phone,
                            latitude=c.latitude,
                            longitude=c.longitude,
                            distance_meters=round(dist, 1),
                            in_geofence=dist <= chm_radius,
                        )
                    )

        # 3. Hospitals
        hospitals = (
            self.db.query(Hospital)
            .options(load_only(Hospital.id, Hospital.name, Hospital.type, Hospital.address, Hospital.phone, Hospital.latitude, Hospital.longitude), lazyload("*"))
            .filter(
                Hospital.is_active == True,  # noqa: E712
                Hospital.is_deleted == False,  # noqa: E712
                Hospital.latitude.isnot(None),
                Hospital.longitude.isnot(None),
                *_box_conditions(Hospital, box),
                *_scope_conditions(Hospital, scope),
            )
            .all()
        )
        for h in hospitals:
            if h.latitude is not None and h.longitude is not None:
                dist = haversine_distance_meters(latitude, longitude, h.latitude, h.longitude)
                if dist <= radius_meters:
                    results.append(
                        NearbyCustomerItem(
                            id=h.id,
                            customer_type="HOSPITAL",
                            name=h.name,
                            category_or_type=h.type,
                            address=h.address,
                            phone=h.phone,
                            latitude=h.latitude,
                            longitude=h.longitude,
                            distance_meters=round(dist, 1),
                            in_geofence=dist <= doc_radius,
                        )
                    )

        # 4. Stockists
        stockists = (
            self.db.query(Stockist)
            .options(load_only(Stockist.id, Stockist.agency_name, Stockist.address, Stockist.phone, Stockist.latitude, Stockist.longitude), lazyload("*"))
            .filter(
                Stockist.is_active == True,  # noqa: E712
                Stockist.is_deleted == False,  # noqa: E712
                Stockist.latitude.isnot(None),
                Stockist.longitude.isnot(None),
                *_box_conditions(Stockist, box),
                *_scope_conditions(Stockist, scope),
            )
            .all()
        )
        for s in stockists:
            if s.latitude is not None and s.longitude is not None:
                dist = haversine_distance_meters(latitude, longitude, s.latitude, s.longitude)
                if dist <= radius_meters:
                    results.append(
                        NearbyCustomerItem(
                            id=s.id,
                            customer_type="STOCKIST",
                            name=s.agency_name,
                            category_or_type="Stockist",
                            address=s.address,
                            phone=s.phone,
                            latitude=s.latitude,
                            longitude=s.longitude,
                            distance_meters=round(dist, 1),
                            in_geofence=dist <= chm_radius,
                        )
                    )

        # Sort ascending by closest distance
        results.sort(key=lambda x: x.distance_meters)
        return results

    # CSV/EXCEL BATCH IMPORT (P2-B-06)
    def import_customers_csv(
        self,
        csv_content: str,
        entity_type: str,
        current_user: User,
    ) -> ImportReportResponse:
        """Parse CSV rows and import customer entities with row-by-row error report."""
        f = io.StringIO(csv_content)
        reader = csv.DictReader(f)

        imported_count = 0
        failed_count = 0
        errors: list[ImportRowError] = []
        row_num = 1

        for row in reader:
            row_num += 1
            try:
                if entity_type.upper() == "DOCTOR":
                    name = row.get("full_name") or row.get("name")
                    if not name or not name.strip():
                        raise ValueError("full_name is required")
                    lat = float(row["latitude"]) if row.get("latitude") else None
                    lon = float(row["longitude"]) if row.get("longitude") else None
                    self.repo.create_doctor(
                        full_name=name.strip(),
                        specialization=row.get("specialization"),
                        category=row.get("category", "A"),
                        phone=row.get("phone"),
                        clinic_name=row.get("clinic_name"),
                        address=row.get("address"),
                        latitude=lat,
                        longitude=lon,
                        created_by_user_id=current_user.id,
                    )
                elif entity_type.upper() == "CHEMIST":
                    shop_name = row.get("shop_name") or row.get("name")
                    if not shop_name or not shop_name.strip():
                        raise ValueError("shop_name is required")
                    lat = float(row["latitude"]) if row.get("latitude") else None
                    lon = float(row["longitude"]) if row.get("longitude") else None
                    self.repo.create_chemist(
                        shop_name=shop_name.strip(),
                        contact_person=row.get("contact_person"),
                        phone=row.get("phone"),
                        address=row.get("address"),
                        latitude=lat,
                        longitude=lon,
                        created_by_user_id=current_user.id,
                    )
                imported_count += 1
            except Exception as e:
                failed_count += 1
                errors.append(
                    ImportRowError(
                        row_number=row_num,
                        entity=entity_type,
                        error_message=str(e),
                    )
                )

        customers_imported(self.db, entity_type.upper(), imported_count, failed_count, current_user)
        self.db.commit()
        return ImportReportResponse(
            total_rows=imported_count + failed_count,
            imported_count=imported_count,
            failed_count=failed_count,
            errors=errors,
        )

    def delete_doctor(self, doctor_id: int, current_user: User) -> dict[str, str]:
        """Soft-delete doctor."""
        doc = self.repo.get_doctor_by_id(doctor_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Doctor {doctor_id} not found",
            )
        doc.is_deleted = True
        doc.is_active = False
        doc.updated_by = current_user.id
        self.db.commit()
        return {"status": "success", "message": f"Doctor '{doc.full_name}' deleted successfully"}

    def delete_chemist(self, chemist_id: int, current_user: User) -> dict[str, str]:
        """Soft-delete chemist."""
        chm = self.repo.get_chemist_by_id(chemist_id)
        if not chm:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chemist {chemist_id} not found",
            )
        chm.is_deleted = True
        chm.is_active = False
        chm.updated_by = current_user.id
        self.db.commit()
        return {"status": "success", "message": f"Chemist '{chm.shop_name}' deleted successfully"}

    def delete_stockist(self, stockist_id: int, current_user: User) -> dict[str, str]:
        """Soft-delete stockist."""
        stk = self.repo.get_stockist_by_id(stockist_id)
        if not stk:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Stockist {stockist_id} not found",
            )
        stk.is_deleted = True
        stk.is_active = False
        stk.updated_by = current_user.id
        self.db.commit()
        return {"status": "success", "message": f"Stockist '{stk.agency_name}' deleted successfully"}

    def delete_hospital(self, hospital_id: int, current_user: User) -> dict[str, str]:
        """Soft-delete hospital."""
        hsp = self.repo.get_hospital_by_id(hospital_id)
        if not hsp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Hospital {hospital_id} not found",
            )
        hsp.is_deleted = True
        hsp.is_active = False
        hsp.updated_by = current_user.id
        self.db.commit()
        return {"status": "success", "message": f"Hospital '{hsp.name}' deleted successfully"}
