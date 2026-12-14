from __future__ import annotations

import io
import zipfile
from datetime import date
from fastapi.testclient import TestClient
import fitz
from cryptography.fernet import Fernet

from ttbill import db
from ttbill import api as api_module
from ttbill.api import app, get_db
from ttbill.pipeline import recompute
from ttbill.reminders import pending_reminders


def _install_test_db_override(postgres_test_url):
    def override_get_db():
        connection = db.connect(url=postgres_test_url, initialize=False)
        try:
            yield connection
        finally:
            connection.close()
    app.dependency_overrides[get_db] = override_get_db


def _developer_client(client, password="DevelopmentPassword123!"):
    setup = client.post("/api/v1/auth/setup-password", json={
        "username": "MAD500279", "setup_key": "test-admin-setup-key", "password": password,
    })
    assert setup.status_code == 200, setup.text
    login = client.post("/api/v1/auth/login", json={"username": "MAD500279", "password": password})
    assert login.status_code == 200, login.text
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    return client


def test_private_api_rejects_requests_without_bearer_token(postgres_test_url):
    _install_test_db_override(postgres_test_url)
    try:
        client = TestClient(app)
        response = client.get("/api/v1/months")
        assert response.status_code == 401
        assert response.json()["detail"] == "Authentication required."
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_postgres_api_directory_dashboard_and_bill_preview(monkeypatch, postgres_test_url, tmp_path):
    monkeypatch.setenv("TTBILL_INITIAL_ADMIN_SETUP_KEY", "test-admin-setup-key")
    monkeypatch.setenv("TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    _install_test_db_override(postgres_test_url)
    client = _developer_client(TestClient(app))
    try:
        invalid = client.put("/api/v1/staff/P-001", json={
            "name": "Alice Example", "active_from": "2026-03-10", "inactive_from": "2026-02-10",
        })
        assert invalid.status_code == 422
        inactive_without_date = client.put("/api/v1/staff/P-001", json={
            "name": "Alice Example", "active": False,
        })
        assert inactive_without_date.status_code == 422
        response = client.put("/api/v1/staff/P-001", json={
            "name": "Alice Example", "email": "alice@example.org", "is_manager": False,
            "active": True, "active_from": "2026-01-01", "inactive_from": None,
        })
        assert response.status_code == 200
        response = client.put("/api/v1/lines/99123456", json={
            "plan": "Mobile", "per_number": "P-001", "display_name": "Alice Example",
            "file_tag": "main", "file_label": "ALICE", "active": True,
            "active_from": "2026-01-01", "inactive_from": None,
        })
        assert response.status_code == 200
        second_number = client.put("/api/v1/lines/21698765432", json={
            "per_number": "P-001", "display_name": "Alice Example", "file_tag": "main",
            "file_label": "ALICE", "active": True,
        })
        assert second_number.status_code == 409
        typo = client.put("/api/v1/lines/0021698765432", json={
            "per_number": None, "display_name": "Unassigned typo", "file_tag": "main",
            "file_label": "TYPO", "active": True,
        })
        assert typo.status_code == 200
        assert typo.json()["phone"] == "98765432"
        assert client.delete("/api/v1/lines/+21698765432").status_code == 200

        connection = db.connect(url=postgres_test_url, initialize=False)
        parsed = {"file": "invoice.pdf", "invoice_no": "TEST-2026-01", "total_ht": 18.0,
                  "sum_lines": 18.0, "warnings": []}
        invoice_id = db.save_invoice(connection, "2026-01", parsed)
        line_id = db.save_line_bill(connection, "2026-01", "99123456", invoice_id, {
            "E": 1, "F": 1, "G": 18.0, "H": 100.0, "I": 10.0, "J": 5.0,
            "K": 2.0, "L": 1.0, "header_clips": [], "sections": [],
        }, "P-001")
        pdf_path = tmp_path / "bill.pdf"
        pdf = fitz.open()
        pdf.new_page()
        pdf.save(str(pdf_path))
        pdf.close()
        connection.execute("UPDATE line_bills SET pdf_path=?,pdf_alt_path=? WHERE id=?",
                           (str(pdf_path), str(pdf_path), line_id))
        connection.execute("""INSERT INTO declarations(line_bill_id,sent_at,replied_at,declared_voice)
            VALUES(?,?,?,?)""", (line_id, "2026-02-01", "2026-02-02", 3.0))
        recompute(connection, "2026-01")
        connection.execute("UPDATE declarations SET sent_at=?,replied_at=NULL WHERE line_bill_id=?",
                           ("2026-01-01", line_id))
        connection.commit()
        assert client.delete("/api/v1/lines/99123456").status_code == 409
        assert pending_reminders(connection, today=date(2026, 1, 14)) == []
        assert len(pending_reminders(connection, today=date(2026, 1, 15))) == 1
        connection.execute("UPDATE declarations SET replied_at=? WHERE line_bill_id=?",
                           ("2026-02-02", line_id))
        connection.commit()
        connection.close()

        directory = client.get("/api/v1/directory").json()
        assert directory["staff"][0]["name"] == "Alice Example"
        assert directory["staff"][0]["first_name"] == "Alice"
        assert directory["staff"][0]["last_name"] == "Example"
        assert directory["lines"][0]["phone"] == "99123456"
        dashboard = client.get("/api/v1/dashboard/2026").json()
        assert dashboard["median_billed"] == 18
        assert dashboard["total_to_deduct"] == 11
        assert dashboard["private_declared"] == 3
        assert dashboard["response_rate"] == 100
        assert dashboard["users"][0]["min_monthly_bill"] == 18
        assert dashboard["users"][0]["max_monthly_deduction"] == 11
        assert dashboard["users"][0]["min_data_usage"] == 100
        chart = client.post("/api/v1/dashboard-charts", json={
            "title": "Monthly billed", "metric": "billed", "group_by": "month",
            "aggregation": "total", "chart_type": "bar",
        })
        assert chart.status_code == 200
        chart_data = client.get(f"/api/v1/dashboard-charts/{chart.json()['id']}/data", params={"year": 2026})
        assert chart_data.json()["points"] == [{"label": "2026-01", "value": 18.0}]
        bills = client.get("/api/v1/bills", params={"month": "2026-01"}).json()
        assert "Bonjour Alice Example" in bills[0]["email_preview"]
        assert "pdf_path" not in bills[0]
        archive_response = client.get("/api/v1/bills/archive", params={"month": "2026-01", "format": "standard"})
        assert archive_response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive_response.content)) as archive:
            assert archive.namelist() == ["2026-01_bills_standard/bill.pdf"]

        mail_save = client.put("/api/v1/admin/mail-settings", json={
            "provider": "graph", "sender": "Phonebilling@example.org", "graph_tenant_id": "tenant-id",
            "graph_client_id": "client-id", "graph_client_secret": "never-store-this-as-plain-text",
            "smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_username": "", "smtp_password": "",
        })
        assert mail_save.status_code == 200
        mail_read = client.get("/api/v1/admin/mail-settings").json()
        assert mail_read["has_graph_secret"] is True
        assert "graph_client_secret" not in mail_read
        connection = db.connect(url=postgres_test_url, initialize=False)
        stored_config = connection.execute("SELECT setting_value FROM app_settings WHERE setting_key='mail_config'").fetchone()[0]
        assert "never-store-this-as-plain-text" not in stored_config
        connection.close()

        created = client.post("/api/v1/admin/accounts", json={
            "username": "SUPERVISOR1", "display_name": "Test Supervisor", "role_names": ["supervisor"],
        })
        assert created.status_code == 200
        setup_code = created.json()["setup_code"]
        supervisor_setup = client.post("/api/v1/auth/setup-password", json={
            "username": "SUPERVISOR1", "setup_key": setup_code, "password": "SupervisorPassword123!",
        })
        assert supervisor_setup.status_code == 200
        connection = db.connect(url=postgres_test_url, initialize=False)
        password_hash = connection.execute("SELECT password_hash FROM app_users WHERE username='SUPERVISOR1'").fetchone()[0]
        assert password_hash.startswith("pbkdf2_sha256$")
        assert password_hash != "SupervisorPassword123!"
        connection.close()
        supervisor_login = client.post("/api/v1/auth/login", json={
            "username": "SUPERVISOR1", "password": "SupervisorPassword123!",
        })
        supervisor = TestClient(app, headers={"Authorization": f"Bearer {supervisor_login.json()['access_token']}"})
        assert supervisor.get("/api/v1/bills", params={"month": "2026-01"}).status_code == 200
        assert supervisor.get("/api/v1/directory").status_code == 403
        assert supervisor.post("/api/v1/dashboard-charts", json={
            "title": "Should be denied", "metric": "billed", "group_by": "month",
            "aggregation": "total", "chart_type": "bar",
        }).status_code == 403

        connection = db.connect(url=postgres_test_url, initialize=False)
        connection.execute("UPDATE declarations SET sent_at=NULL WHERE line_bill_id=?", (line_id,))
        connection.commit()
        connection.close()

        monkeypatch.setattr(api_module, "mail_configured", lambda config=None: True)

        def fail_send(*args, **kwargs):
            raise RuntimeError("Graph unavailable")

        monkeypatch.setattr(api_module, "send_email", fail_send)
        failed_send = client.post(f"/api/v1/bills/{line_id}/send", json={"format": "standard"})
        assert failed_send.status_code == 502
        connection = db.connect(url=postgres_test_url, initialize=False)
        assert connection.execute("SELECT sent_at FROM declarations WHERE line_bill_id=?", (line_id,)).fetchone()[0] is None
        connection.close()

        monkeypatch.setattr(api_module, "send_email", lambda *args, **kwargs: True)
        successful_send = client.post(f"/api/v1/bills/{line_id}/send", json={"format": "standard"})
        assert successful_send.status_code == 200
        assert successful_send.json()["sent"] is True
        connection = db.connect(url=postgres_test_url, initialize=False)
        assert connection.execute("SELECT sent_at FROM declarations WHERE line_bill_id=?", (line_id,)).fetchone()[0]
        connection.close()
    finally:
        app.dependency_overrides.pop(get_db, None)
