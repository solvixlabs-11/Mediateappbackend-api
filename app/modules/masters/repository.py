"""Master data database repository."""

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.modules.masters.models import DEDICATED_MASTERS, Area, City, MasterItem, State


class MasterRepository:
    """Repository handling database operations for Master items, States, Cities, Areas."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # Master Items
    def list_items(
        self, item_type: str | None = None, active_only: bool = True
    ) -> list[MasterItem]:
        """List master items with optional type and active status filters."""
        dedicated = DEDICATED_MASTERS.get((item_type or "").upper())
        model = dedicated or MasterItem
        query = self.db.query(model).filter(model.is_deleted == False)  # noqa: E712
        if item_type and not dedicated:
            query = query.filter(MasterItem.type == item_type.upper())
        if active_only:
            query = query.filter(model.is_active == True)  # noqa: E712
        return query.order_by(model.sort_order.asc(), model.name.asc()).all()

    def list_generic_items_by_type(
        self, item_types: list[str], active_only: bool = True
    ) -> dict[str, list[MasterItem]]:
        """``list_items`` for several generic (``master_items``) types in one query, grouped by type.

        Each type's list keeps ``list_items``' order (sort_order, then name). Types that live in their own
        table (``DEDICATED_MASTERS``) are not handled here."""
        types = [t.upper() for t in item_types]
        query = self.db.query(MasterItem).filter(
            MasterItem.is_deleted == False,  # noqa: E712
            MasterItem.type.in_(types),
        )
        if active_only:
            query = query.filter(MasterItem.is_active == True)  # noqa: E712
        grouped: dict[str, list[MasterItem]] = {t: [] for t in types}
        for item in query.order_by(MasterItem.sort_order.asc(), MasterItem.name.asc()).all():
            grouped[item.type.upper()].append(item)
        return grouped

    def search_items(
        self,
        item_type: str,
        search: str | None,
        field: str | None,
        active_only: bool,
        offset: int,
        limit: int,
    ) -> tuple[list, int]:
        """Search/paginate master items of one type. Returns (rows, total matches)."""
        model = DEDICATED_MASTERS.get(item_type.upper(), MasterItem)
        query = self.db.query(model).filter(model.is_deleted == False)  # noqa: E712
        if model is MasterItem:
            query = query.filter(MasterItem.type == item_type.upper())
        if active_only:
            query = query.filter(model.is_active == True)  # noqa: E712
        if search and search.strip():
            like = f"%{search.strip()}%"
            columns = {
                "name": model.name,
                "code": model.code,
                "description": model.description,
            }
            if field in columns:
                query = query.filter(columns[field].ilike(like))
            else:
                query = query.filter(or_(*(c.ilike(like) for c in columns.values())))
        total = query.count()
        rows = (
            query.order_by(model.sort_order.asc(), model.name.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return rows, total

    def get_typed_item(self, item_type: str, item_id: int):
        """Get one row of ``item_type`` (dedicated table or master_items) by id."""
        model = DEDICATED_MASTERS.get(item_type.upper(), MasterItem)
        query = self.db.query(model).filter(model.id == item_id, model.is_deleted == False)  # noqa: E712
        if model is MasterItem:
            query = query.filter(MasterItem.type == item_type.upper())
        return query.first()

    def find_by_code(self, item_type: str, code: str):
        """Find a row by type+code including soft-deleted ones (so it can be revived)."""
        model = DEDICATED_MASTERS.get(item_type.upper(), MasterItem)
        query = self.db.query(model).filter(model.code == code)
        if model is MasterItem:
            query = query.filter(MasterItem.type == item_type.upper())
        return query.first()

    def get_item_by_id(self, item_id: int) -> MasterItem | None:
        """Get MasterItem by ID."""
        return (
            self.db.query(MasterItem)
            .filter(MasterItem.id == item_id, MasterItem.is_deleted == False)  # noqa: E712
            .first()
        )

    def get_item_by_type_code(self, item_type: str, code: str) -> MasterItem | None:
        """Get MasterItem by type and unique code."""
        return (
            self.db.query(MasterItem)
            .filter(
                MasterItem.type == item_type.upper(),
                MasterItem.code == code.upper(),
                MasterItem.is_deleted == False,  # noqa: E712
            )
            .first()
        )

    def create_item(
        self,
        item_type: str,
        code: str,
        name: str,
        description: str | None = None,
        sort_order: int = 0,
        created_by_user_id: int | None = None,
    ):
        """Create a new master row (dedicated table for designation/qualification/specialization)."""
        dedicated = DEDICATED_MASTERS.get(item_type.upper())
        extra = {} if dedicated else {"type": item_type.upper()}
        item = (dedicated or MasterItem)(
            **extra,
            code=code.upper(),
            name=name.strip(),
            description=description.strip() if description else None,
            sort_order=sort_order,
            is_active=True,
            created_by=created_by_user_id,
        )
        self.db.add(item)
        self.db.flush()
        return item

    # States
    def list_states(self, active_only: bool = True) -> list[State]:
        """List all states."""
        query = self.db.query(State).filter(State.is_deleted == False)  # noqa: E712
        if active_only:
            query = query.filter(State.is_active == True)  # noqa: E712
        return query.order_by(State.name.asc()).all()

    def get_state_by_id(self, state_id: int) -> State | None:
        """Get state by primary key ID."""
        return (
            self.db.query(State)
            .filter(State.id == state_id, State.is_deleted == False)  # noqa: E712
            .first()
        )

    def get_state_by_code(self, code: str) -> State | None:
        """Get state by code."""
        return (
            self.db.query(State)
            .filter(State.code == code.upper(), State.is_deleted == False)  # noqa: E712
            .first()
        )

    def create_state(self, name: str, code: str, created_by_user_id: int | None = None) -> State:
        """Create a new State."""
        state = State(
            name=name.strip(),
            code=code.upper().strip(),
            is_active=True,
            created_by=created_by_user_id,
        )
        self.db.add(state)
        self.db.flush()
        return state

    # Cities
    def list_cities(self, state_id: int | None = None, active_only: bool = True) -> list[City]:
        """List cities optionally filtered by state."""
        query = self.db.query(City).filter(City.is_deleted == False)  # noqa: E712
        if state_id is not None:
            query = query.filter(City.state_id == state_id)
        if active_only:
            query = query.filter(City.is_active == True)  # noqa: E712
        return query.order_by(City.name.asc()).all()

    def get_city_by_id(self, city_id: int) -> City | None:
        """Get city by ID."""
        return (
            self.db.query(City)
            .filter(City.id == city_id, City.is_deleted == False)  # noqa: E712
            .first()
        )

    def create_city(
        self,
        state_id: int,
        name: str,
        code: str | None = None,
        created_by_user_id: int | None = None,
    ) -> City:
        """Create a new City under a State."""
        city = City(
            state_id=state_id,
            name=name.strip(),
            code=code.upper().strip() if code else None,
            is_active=True,
            created_by=created_by_user_id,
        )
        self.db.add(city)
        self.db.flush()
        return city

    # Areas
    def list_areas(self, city_id: int | None = None, active_only: bool = True) -> list[Area]:
        """List areas optionally filtered by city."""
        query = self.db.query(Area).filter(Area.is_deleted == False)  # noqa: E712
        if city_id is not None:
            query = query.filter(Area.city_id == city_id)
        if active_only:
            query = query.filter(Area.is_active == True)  # noqa: E712
        return query.order_by(Area.name.asc()).all()

    def search_areas(
        self, q: str | None, city_id: int | None, limit: int, offset: int = 0
    ) -> list[tuple[int, str, str | None, int, str | None, int | None, str | None]]:
        """One page of active areas matching ``q`` (area or city name contains it, or PIN code starts with it), with their
        city and state names, in one query. Rows: (id, name, pincode, city_id, city_name, state_id, state_name)."""
        query = (
            self.db.query(Area.id, Area.name, Area.pincode, Area.city_id, City.name, City.state_id, State.name)
            .outerjoin(City, City.id == Area.city_id)
            .outerjoin(State, State.id == City.state_id)
            .filter(Area.is_deleted == False, Area.is_active == True)  # noqa: E712
        )
        if city_id is not None:
            query = query.filter(Area.city_id == city_id)
        term = (q or "").strip()
        if term:
            # The user's text is matched literally: %, _ and the escape character itself are not wildcards.
            literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            query = query.filter(
                or_(
                    Area.name.ilike(f"%{literal}%", escape="\\"),
                    City.name.ilike(f"%{literal}%", escape="\\"),
                    Area.pincode.like(f"{literal}%", escape="\\"),
                )
            )
        rows = query.order_by(Area.name.asc(), Area.id.asc()).offset(offset).limit(limit).all()
        return [tuple(r) for r in rows]

    def get_area_by_id(self, area_id: int) -> Area | None:
        """Get area by ID."""
        return (
            self.db.query(Area)
            .filter(Area.id == area_id, Area.is_deleted == False)  # noqa: E712
            .first()
        )

    def create_area(
        self,
        city_id: int,
        name: str,
        pincode: str | None = None,
        created_by_user_id: int | None = None,
    ) -> Area:
        """Create a new Area under a City."""
        area = Area(
            city_id=city_id,
            name=name.strip(),
            pincode=pincode.strip() if pincode else None,
            is_active=True,
            created_by=created_by_user_id,
        )
        self.db.add(area)
        self.db.flush()
        return area

    def delete_item(
        self, item_id: int, user_id: int | None = None, item_type: str | None = None
    ) -> bool:
        """Soft-delete a master row."""
        item = (
            self.get_typed_item(item_type, item_id) if item_type else self.get_item_by_id(item_id)
        )
        if not item:
            return False
        item.is_deleted = True
        item.is_active = False
        item.updated_by = user_id
        return True

    def update_state(
        self,
        state_id: int,
        name: str | None = None,
        code: str | None = None,
        is_active: bool | None = None,
        user_id: int | None = None,
    ) -> State | None:
        """Update a state."""
        state = self.get_state_by_id(state_id)
        if not state:
            return None
        if name is not None:
            state.name = name.strip()
        if code is not None:
            state.code = code.upper().strip()
        if is_active is not None:
            state.is_active = is_active
        state.updated_by = user_id
        return state

    def delete_state(self, state_id: int, user_id: int | None = None) -> bool:
        """Soft-delete a state."""
        state = self.get_state_by_id(state_id)
        if not state:
            return False
        state.is_deleted = True
        state.is_active = False
        state.updated_by = user_id
        return True

    def update_city(
        self,
        city_id: int,
        name: str | None = None,
        code: str | None = None,
        state_id: int | None = None,
        is_active: bool | None = None,
        user_id: int | None = None,
    ) -> City | None:
        """Update a city."""
        city = self.get_city_by_id(city_id)
        if not city:
            return None
        if name is not None:
            city.name = name.strip()
        if code is not None:
            city.code = code.upper().strip()
        if state_id is not None:
            city.state_id = state_id
        if is_active is not None:
            city.is_active = is_active
        city.updated_by = user_id
        return city

    def delete_city(self, city_id: int, user_id: int | None = None) -> bool:
        """Soft-delete a city."""
        city = self.get_city_by_id(city_id)
        if not city:
            return False
        city.is_deleted = True
        city.is_active = False
        city.updated_by = user_id
        return True

    def update_area(
        self,
        area_id: int,
        name: str | None = None,
        pincode: str | None = None,
        city_id: int | None = None,
        is_active: bool | None = None,
        user_id: int | None = None,
    ) -> Area | None:
        """Update an area."""
        area = self.get_area_by_id(area_id)
        if not area:
            return None
        if name is not None:
            area.name = name.strip()
        if pincode is not None:
            area.pincode = pincode.strip()
        if city_id is not None:
            area.city_id = city_id
        if is_active is not None:
            area.is_active = is_active
        area.updated_by = user_id
        return area

    def delete_area(self, area_id: int, user_id: int | None = None) -> bool:
        """Soft-delete an area."""
        area = self.get_area_by_id(area_id)
        if not area:
            return False
        area.is_deleted = True
        area.is_active = False
        area.updated_by = user_id
        return True
