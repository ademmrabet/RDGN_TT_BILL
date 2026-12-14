from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

from ttbill import db


@pytest.fixture
def postgres_test_url():
    url = os.environ.get("TTBILL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TTBILL_TEST_DATABASE_URL to run PostgreSQL integration tests.")
    if "test" not in urlparse(url).path.lower():
        pytest.fail("Refusing to run integration tests: database name must contain 'test'.")
    connection = db.connect(url=url, initialize=True)
    connection.execute("""TRUNCATE TABLE declarations,deductions,line_bills,invoices,lines,staff,audit_log
        RESTART IDENTITY CASCADE""")
    connection.execute("DELETE FROM app_sessions")
    connection.execute("DELETE FROM password_setup_tokens")
    connection.execute("DELETE FROM login_failures")
    connection.execute("DELETE FROM dashboard_charts")
    connection.execute("DELETE FROM app_settings")
    connection.execute("DELETE FROM app_users WHERE username<>'MAD500279'")
    connection.execute("UPDATE app_users SET password_hash=NULL,must_change_password=1,active=1 WHERE username='MAD500279'")
    connection.commit()
    connection.close()
    return url
