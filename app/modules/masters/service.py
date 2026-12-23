"""Master data business service."""

import re

from fastapi import HTTPException, status
from sqlalchemy import false, func
from sqlalchemy.orm import Session

from app.modules.masters.models import DEDICATED_MASTERS, MasterItem
from app.modules.masters.repository import MasterRepository
from app.modules.masters.schemas import (
    AreaCreate,
    AreaOptionResponse,
    AreaResponse,
    AreaUpdate,
    CityCreate,
    CityResponse,
    CityUpdate,
    MasterBulkDropdownsResponse,
    MasterGridPage,
    MasterGridRow,
    MasterItemCreate,
    MasterItemResponse,
    MasterItemUpdate,
    StateCreate,
    StateResponse,
    StateUpdate,
)


class MasterService:
    """Service handling business logic for master data."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = MasterRepository(db)

    def list_items(
        self, item_type: str | None = None, active_only: bool = True
    ) -> list[MasterItemResponse]:
        """Fetch master items optionally filtered by type."""
        items = self.repo.list_items(item_type=item_type, active_only=active_only)
        if not items and item_type:
            from app.modules.masters.seed import seed_masters

            try:
                seed_masters(self.db)
                items = self.repo.list_items(item_type=item_type, active_only=active_only)
            except Exception:
                pass
        return [MasterItemResponse.model_validate(i) for i in items]

    GRID_SEARCH_FIELDS = ("name", "code", "description")
    # Columns each master's grid shows. Qualification / specialization carry only Sr. + Name.
    GRID_COLUMNS = {
        "DESIGNATION": ["sr_no", "name", "description"],
        "QUALIFICATION": ["sr_no", "name"],
        "SPECIALIZATION": ["sr_no", "name"],
    }

    def list_grid(
        self,
        item_type: str,
        search: str | None = None,
        search_by: str | None = None,
        page: int = 1,
        page_size: int = 10,
        active_only: bool = True,
    ) -> MasterGridPage:
        """Paginated, searchable list of one master type, read entirely from the database."""
        if search_by and search_by not in self.GRID_SEARCH_FIELDS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"search_by must be one of {list(self.GRID_SEARCH_FIELDS)}",
            )
        offset = (page - 1) * page_size
        rows, total = self.repo.search_items(
            item_type, search, search_by, active_only, offset, page_size
        )
        items = [
            MasterGridRow(
                sr_no=offset + i,
                id=r.id,
                code=r.code,
                name=r.name,
                description=r.description,
                is_active=r.is_active,
            )
            for i, r in enumerate(rows, start=1)
        ]
        return MasterGridPage(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=(total + page_size - 1) // page_size,
            showing_from=offset + 1 if items else 0,
            showing_to=offset + len(items),
            search_fields=list(self.GRID_SEARCH_FIELDS),
            columns=self.GRID_COLUMNS.get(item_type.upper(), ['sr_no', 'name']),
        )

    # Types whose names must be unique (compared case-insensitively among live rows).
    UNIQUE_NAME_TYPES = frozenset({"CUSTOMER_CATEGORY"})

    def _ensure_unique_name(self, item_type: str, name: str, exclude_id: int | None = None) -> None:
        if item_type.upper() not in self.UNIQUE_NAME_TYPES:
            return
        query = self.db.query(MasterItem.id).filter(
            MasterItem.type == item_type.upper(),
            MasterItem.is_deleted == false(),
            func.upper(MasterItem.name) == name.strip().upper(),
        )
        if exclude_id is not None:
            query = query.filter(MasterItem.id != exclude_id)
        if query.first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A category named '{name.strip()}' already exists",
            )

    def _ensure_category_unused(self, item: MasterItem) -> None:
        """A category still used by customers cannot be deleted (it would orphan their records)."""
        if item.type != "CUSTOMER_CATEGORY":
            return
        from app.modules.customers.models import Doctor

        used = (
            self.db.query(func.count(Doctor.id))
            .filter(
                Doctor.is_deleted == false(),
                func.upper(Doctor.category).in_([item.code.upper(), item.name.upper()]),
            )
            .scalar()
        )
        if used:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Category '{item.name}' is in use by {used} doctor(s) and cannot be deleted. "
                "Move those doctors to another category first.",
            )

    def create_item(
        self,
        payload: MasterItemCreate,
        fallback_type: str | None = None,
        user_id: int | None = None,
    ) -> MasterItemResponse:
        """Create a new master item with unique code check and auto-generation."""
        item_type = (payload.type or fallback_type or "GENERAL").upper().strip()
        code = (
            payload.code
            or re.sub(r"[^A-Za-z0-9]+", "_", payload.name.strip()).upper()
        )[:50]

        self._ensure_unique_name(item_type, payload.name)
        if not payload.code:
            # Name-only create: pick a unique code (NAME, NAME_2, NAME_3 ...) instead of failing.
            code = code or "ITEM"
            base, n = code[:44], 2
            while (taken := self.repo.find_by_code(item_type, code)) and not taken.is_deleted:
                code = f"{base}_{n}"
                n += 1
        existing = self.repo.find_by_code(item_type, code)
        if existing:
            if existing.is_deleted:
                existing.is_deleted = False
                existing.is_active = True
                existing.name = payload.name.strip()
                existing.description = payload.description.strip() if payload.description else None
                existing.sort_order = payload.sort_order
                existing.updated_by = user_id
                self.db.commit()
                self.db.refresh(existing)
                return MasterItemResponse.model_validate(existing)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Master item '{payload.name}' ({code}) already exists in {item_type}",
            )

        item = self.repo.create_item(
            item_type=item_type,
            code=code,
            name=payload.name,
            description=payload.description,
            sort_order=payload.sort_order,
            created_by_user_id=user_id,
        )
        self.db.commit()
        self.db.refresh(item)
        return MasterItemResponse.model_validate(item)

    def update_item(
        self,
        item_id: int,
        payload: MasterItemUpdate,
        user_id: int | None = None,
        item_type: str | None = None,
    ) -> MasterItemResponse:
        """Update existing master item (``item_type`` selects a dedicated table)."""
        item = (
            self.repo.get_typed_item(item_type, item_id)
            if item_type
            else self.repo.get_item_by_id(item_id)
        )
        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Master item with ID {item_id} not found",
            )
        if payload.name is not None:
            if getattr(item, "type", None):
                self._ensure_unique_name(item.type, payload.name, exclude_id=item.id)
            item.name = payload.name.strip()
        if payload.description is not None:
            item.description = payload.description.strip()
        if payload.sort_order is not None:
            item.sort_order = payload.sort_order
        if payload.is_active is not None:
            item.is_active = payload.is_active

        item.updated_by = user_id
        self.db.commit()
        self.db.refresh(item)
        return MasterItemResponse.model_validate(item)

    def delete_item(
        self, item_id: int, user_id: int | None = None, item_type: str | None = None
    ) -> dict[str, str]:
        """Soft-delete a master item (``item_type`` selects a dedicated table)."""
        item = (
            self.repo.get_typed_item(item_type, item_id)
            if item_type
            else self.repo.get_item_by_id(item_id)
        )
        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Master item with ID {item_id} not found",
            )
        self._ensure_category_unused(item)
        self.repo.delete_item(item_id, user_id=user_id, item_type=item_type)
        self.db.commit()
        return {"status": "success", "message": f"Item {item_id} deleted successfully"}

    def confirm_item(
        self, item_type: str, item_id: int, user_id: int | None = None
    ) -> MasterItemResponse:
        """Mark a provisional master item as confirmed."""
        item = self.repo.get_item_by_id(item_id)
        if not item or (item.type != item_type.upper().strip()):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Master item {item_id} of type '{item_type}' not found",
            )
        item.is_provisional = False
        item.updated_by = user_id
        self.db.commit()
        self.db.refresh(item)
        return MasterItemResponse.model_validate(item)

    def confirm_bulk(
        self, item_type: str, item_ids: list[int], user_id: int | None = None
    ) -> list[MasterItemResponse]:
        """Bulk confirm provisional master items for a given type."""
        items = (
            self.db.query(MasterItem)
            .filter(
                MasterItem.type == item_type.upper().strip(),
                MasterItem.id.in_(item_ids),
                MasterItem.is_deleted == False,
            )
            .all()
        )
        for it in items:
            it.is_provisional = False
            it.updated_by = user_id
        self.db.commit()
        for it in items:
            self.db.refresh(it)
        return [MasterItemResponse.model_validate(it) for it in items]


    def list_states(self, active_only: bool = True) -> list[StateResponse]:
        """Fetch all states."""
        states = self.repo.list_states(active_only=active_only)
        return [StateResponse.model_validate(s) for s in states]

    def create_state(self, payload: StateCreate, user_id: int | None = None) -> StateResponse:
        """Create a new State."""
        existing = self.repo.get_state_by_code(payload.code)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"State with code '{payload.code}' already exists",
            )
        state = self.repo.create_state(
            name=payload.name,
            code=payload.code,
            created_by_user_id=user_id,
        )
        self.db.commit()
        self.db.refresh(state)
        return StateResponse.model_validate(state)

    def update_state(
        self, state_id: int, payload: StateUpdate, user_id: int | None = None
    ) -> StateResponse:
        """Update existing State."""
        state = self.repo.update_state(
            state_id=state_id,
            name=payload.name,
            code=payload.code,
            is_active=payload.is_active,
            user_id=user_id,
        )
        if not state:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"State with ID {state_id} not found",
            )
        self.db.commit()
        self.db.refresh(state)
        return StateResponse.model_validate(state)

    def delete_state(self, state_id: int, user_id: int | None = None) -> dict[str, str]:
        """Delete / soft-delete a state with relational check."""
        cities = self.repo.list_cities(state_id=state_id, active_only=True)
        if cities:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot delete state: {len(cities)} active cities are assigned to it.",
            )
        success = self.repo.delete_state(state_id, user_id=user_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"State with ID {state_id} not found",
            )
        self.db.commit()
        return {"status": "success", "message": f"State {state_id} deleted successfully"}

    def list_cities(
        self, state_id: int | None = None, active_only: bool = True
    ) -> list[CityResponse]:
        """Fetch cities optionally filtered by state."""
        cities = self.repo.list_cities(state_id=state_id, active_only=active_only)
        return [CityResponse.model_validate(c) for c in cities]

    def create_city(self, payload: CityCreate, user_id: int | None = None) -> CityResponse:
        """Create a new City under a State."""
        state = self.repo.get_state_by_id(payload.state_id)
        if not state:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"State with ID {payload.state_id} not found",
            )
        city = self.repo.create_city(
            state_id=payload.state_id,
            name=payload.name,
            code=payload.code,
            created_by_user_id=user_id,
        )
        self.db.commit()
        self.db.refresh(city)
        return CityResponse.model_validate(city)

    def update_city(
        self, city_id: int, payload: CityUpdate, user_id: int | None = None
    ) -> CityResponse:
        """Update existing City."""
        city = self.repo.update_city(
            city_id=city_id,
            name=payload.name,
            code=payload.code,
            state_id=payload.state_id,
            is_active=payload.is_active,
            user_id=user_id,
        )
        if not city:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"City with ID {city_id} not found",
            )
        self.db.commit()
        self.db.refresh(city)
        return CityResponse.model_validate(city)

    def delete_city(self, city_id: int, user_id: int | None = None) -> dict[str, str]:
        """Delete / soft-delete a city with relational check."""
        areas = self.repo.list_areas(city_id=city_id, active_only=True)
        if areas:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot delete city: {len(areas)} active areas are assigned to it.",
            )
        success = self.repo.delete_city(city_id, user_id=user_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"City with ID {city_id} not found",
            )
        self.db.commit()
        return {"status": "success", "message": f"City {city_id} deleted successfully"}

    def list_areas(
        self, city_id: int | None = None, active_only: bool = True
    ) -> list[AreaResponse]:
        """Fetch areas optionally filtered by city."""
        areas = self.repo.list_areas(city_id=city_id, active_only=active_only)
        return [AreaResponse.model_validate(a) for a in areas]

    def search_areas(
        self, q: str | None, city_id: int | None, limit: int, offset: int = 0
    ) -> list[AreaOptionResponse]:
        """A bounded page of areas for type-ahead pickers (instead of downloading the whole area master)."""
        rows = self.repo.search_areas(q=q, city_id=city_id, limit=limit, offset=offset)
        return [
            AreaOptionResponse(
                id=r[0], name=r[1], pincode=r[2], city_id=r[3], city_name=r[4], state_id=r[5], state_name=r[6]
            )
            for r in rows
        ]

    def create_area(self, payload: AreaCreate, user_id: int | None = None) -> AreaResponse:
        """Create a new Area under a City."""
        city = self.repo.get_city_by_id(payload.city_id)
        if not city:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"City with ID {payload.city_id} not found",
            )
        area = self.repo.create_area(
            city_id=payload.city_id,
            name=payload.name,
            pincode=payload.pincode,
            created_by_user_id=user_id,
        )
        self.db.commit()
        self.db.refresh(area)
        return AreaResponse.model_validate(area)

    def update_area(
        self, area_id: int, payload: AreaUpdate, user_id: int | None = None
    ) -> AreaResponse:
        """Update existing Area."""
        area = self.repo.update_area(
            area_id=area_id,
            name=payload.name,
            pincode=payload.pincode,
            city_id=payload.city_id,
            is_active=payload.is_active,
            user_id=user_id,
        )
        if not area:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Area with ID {area_id} not found",
            )
        self.db.commit()
        self.db.refresh(area)
        return AreaResponse.model_validate(area)

    def delete_area(self, area_id: int, user_id: int | None = None) -> dict[str, str]:
        """Delete / soft-delete an area."""
        success = self.repo.delete_area(area_id, user_id=user_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Area with ID {area_id} not found",
            )
        self.db.commit()
        return {"status": "success", "message": f"Area {area_id} deleted successfully"}

    def get_bulk_dropdowns(self) -> MasterBulkDropdownsResponse:
        """Fetch common masters bundle in a single call for client offline caching."""
        # The generic types come from master_items in one query (was one query per type). A type with no rows
        # still goes through list_items, which keeps its seed-and-retry behaviour.
        generic_types = [
            t
            for t in (
                "SPECIALIZATION", "CUSTOMER_CATEGORY", "VISIT_PRIORITY", "QUALIFICATION", "DOCTOR_TYPE",
                "STORE_TYPE", "DISTRIBUTOR_TYPE", "CREDIT_TERMS", "ZONE", "CITY_TIER", "HOSPITAL_TYPE",
                "DIVISION", "DESIGNATION", "CUSTOMER_TYPE", "APPROVAL_STATUS",
            )
            if t not in DEDICATED_MASTERS
        ]
        grouped = self.repo.list_generic_items_by_type(generic_types, active_only=True)

        def items(item_type: str) -> list[MasterItemResponse]:
            rows = grouped.get(item_type)
            if not rows:  # dedicated table, or empty type (seed fallback)
                return self.list_items(item_type=item_type, active_only=True)
            return [MasterItemResponse.model_validate(i) for i in rows]

        specs = items("SPECIALIZATION")
        categories = items("CUSTOMER_CATEGORY")
        priorities = items("VISIT_PRIORITY")
        states = self.list_states(active_only=True)
        qualifications = items("QUALIFICATION")
        doctor_types = items("DOCTOR_TYPE")
        store_types = items("STORE_TYPE")
        distributor_types = items("DISTRIBUTOR_TYPE")
        credit_terms = items("CREDIT_TERMS")
        zones = items("ZONE")
        city_tiers = items("CITY_TIER")
        hospital_types = items("HOSPITAL_TYPE")
        divisions = items("DIVISION")
        designations = items("DESIGNATION")
        customer_types = items("CUSTOMER_TYPE")
        approval_statuses = items("APPROVAL_STATUS")

        return MasterBulkDropdownsResponse(
            specializations=specs,
            categories=categories,
            priorities=priorities,
            states=states,
            qualifications=qualifications,
            doctor_types=doctor_types,
            store_types=store_types,
            distributor_types=distributor_types,
            credit_terms=credit_terms,
            zones=zones,
            city_tiers=city_tiers,
            hospital_types=hospital_types,
            divisions=divisions,
            designations=designations,
            customer_types=customer_types,
            approval_statuses=approval_statuses,
        )
