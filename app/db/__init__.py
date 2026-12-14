"""Database module: exports Base and ensures all model registries are loaded."""

import app.modules.approvals.models  # noqa: F401
import app.modules.attendance.models  # noqa: F401
import app.modules.auth.models  # noqa: F401
import app.modules.common.models  # noqa: F401
import app.modules.company_profile.models  # noqa: F401
import app.modules.customers.models  # noqa: F401
import app.modules.dcr.models  # noqa: F401
import app.modules.deviations.models  # noqa: F401
import app.modules.employee_areas.models  # noqa: F401
import app.modules.files.models  # noqa: F401
import app.modules.hierarchy.models  # noqa: F401
import app.modules.holidays.models  # noqa: F401
import app.modules.leaves.models  # noqa: F401
import app.modules.mappings.models  # noqa: F401
import app.modules.masters.models  # noqa: F401
import app.modules.meetings.models  # noqa: F401
import app.modules.notifications.models  # noqa: F401
import app.modules.releases.models  # noqa: F401
import app.modules.reports.models  # noqa: F401
import app.modules.security.models  # noqa: F401
import app.modules.settings.models  # noqa: F401
import app.modules.tasks.models  # noqa: F401
import app.modules.territories.models  # noqa: F401
import app.modules.tourplan.models  # noqa: F401
import app.modules.tours.models  # noqa: F401
import app.modules.users.models  # noqa: F401
from app.db.base import Base

__all__ = ["Base"]
