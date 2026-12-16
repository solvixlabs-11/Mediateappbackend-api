"""Pytest test fixtures.

The test suite must never touch a real database. Several tests/scripts use the application's own
``SessionLocal`` (they do not override ``get_db``); without the guard below those would run against whatever
``DATABASE_URL`` the developer's ``.env`` points to (e.g. a local SQL Server) and write login-failure counters,
lockouts and audit rows into it. The environment variable is therefore forced to a throw-away SQLite file
*before* any application module is imported.
"""

import atexit
import os
import shutil
import tempfile
from collections.abc import Generator
from pathlib import Path

_APP_DB_DIR = tempfile.mkdtemp(prefix="mediate_pytest_")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_APP_DB_DIR, 'app.db').as_posix()}"
atexit.register(shutil.rmtree, _APP_DB_DIR, ignore_errors=True)
# Many tests share one client IP; rate limiting is switched on explicitly by the tests that cover it.
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["SCHEDULER_ENABLED"] = "false"  # tests call the reminder job directly
# ENVIRONMENT has no default (fail closed); the suite is a development environment with demo hints on.
os.environ["ENVIRONMENT"] = "development"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import app.db  # noqa: F401,E402
from app.db.base import Base  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.modules.masters.seed import seed_masters  # noqa: E402
from app.modules.users.seed import seed_database  # noqa: E402
from tests.auth_helpers import sign_in  # noqa: E402
from tests.fixture_accounts import seed_test_accounts  # noqa: E402

# In-memory SQLite engine for tests
SQLALCHEMY_TEST_DATABASE_URL = "sqlite:///:memory:"

test_engine = create_engine(
    SQLALCHEMY_TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="session", autouse=True)
def setup_test_db() -> Generator[None, None, None]:
    """Create all tables in memory for testing and seed baseline data."""
    from app.db.session import engine as app_engine

    assert app_engine.url.get_backend_name() == "sqlite", "tests must not run against a real database"

    # In-memory DB (tests that override get_db) and the app's own throw-away SQLite file
    # (tests/scripts that use SessionLocal directly) are seeded identically.
    for bind, factory in ((test_engine, TestingSessionLocal), (app_engine, sessionmaker(bind=app_engine))):
        Base.metadata.create_all(bind=bind)
        session = factory()
        try:
            seed_database(session, with_accounts=False)
            seed_test_accounts(session)
            seed_masters(session)
            from seed import seed_territory_master

            seed_territory_master.run(session)
            if bind is app_engine:
                # Extra reference data some SessionLocal-based tests expect (release notes)
                from seed import seed_app_releases

                seed_app_releases.run(session, dev=True)
            session.commit()
        finally:
            session.close()
    yield
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.drop_all(bind=app_engine)


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    """Provide a transactional database session for each test."""
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session: Session) -> Generator[TestClient, None, None]:
    """Provide a TestClient with database session override."""

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def admin_headers(client: TestClient) -> dict[str, str]:
    """Authorization header for the seeded test ADMIN account."""
    res = sign_in(client, "admin@mediatehealthcare.com", "Admin@123")
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    res = sign_in(client, email, password)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
def mr_headers(client: TestClient) -> dict[str, str]:
    """Authorization header for the seeded test MR account."""
    return _login_headers(client, "mr@mediatehealthcare.com", "Mr@123")


@pytest.fixture
def mgr_headers(client: TestClient) -> dict[str, str]:
    """Authorization header for the seeded test MANAGER account."""
    return _login_headers(client, "manager@mediatehealthcare.com", "Manager@123")
