"""Password hashing, sessions, role seeding, and permission resolution."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone


PASSWORD_ITERATIONS = 600_000
DEFAULT_ADMIN_USERNAME = "MAD500279"

PERMISSIONS = {
    "environment.development": "Use the Development environment",
    "dashboard.view": "View annual dashboard and charts",
    "dashboard.charts.manage": "Create and manage dashboard charts",
    "directory.view": "View staff and phone directory",
    "staff.manage": "Add and edit billed staff records",
    "lines.manage": "Assign, edit, and remove phone numbers",
    "invoices.process": "Upload and process monthly invoices",
    "bills.view": "View processed bills",
    "bills.download": "Download bill PDFs and archives",
    "bills.send": "Send bills by email",
    "transmissions.record": "Record bill transmission dates",
    "declarations.manage": "Record declarations and replies",
    "deductions.export": "Export deductions workbooks",
    "reminders.view": "View due reminders",
    "reminders.send": "Send due reminders",
    "accounts.manage": "Create, edit, and disable app accounts",
    "roles.manage": "Create roles and change their permissions",
    "mail.settings.manage": "Configure and test the Phonebilling mailbox",
}

DEFAULT_ROLE_PERMISSIONS = {
    "developer": set(PERMISSIONS),
    "supervisor": {
        "dashboard.view", "bills.view", "bills.download", "bills.send",
    },
    "backup": {
        "dashboard.view", "directory.view", "invoices.process", "bills.view",
        "bills.download", "bills.send", "transmissions.record", "declarations.manage",
        "deductions.export", "reminders.view", "reminders.send",
    },
}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Use a password with at least 12 characters.")
    if len(password) > 1024:
        raise ValueError("Password is too long.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        PASSWORD_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str | None) -> bool:
    if not password or not stored:
        return False
    try:
        algorithm, rounds, salt_text, digest_text = stored.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        rounds = int(rounds)
        if rounds < 100_000 or rounds > 2_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, UnicodeError):
        return False


def session_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(connection, user_id: int, lifetime_hours: int = 8) -> tuple[str, str]:
    token = secrets.token_urlsafe(48)
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=lifetime_hours)).isoformat(timespec="seconds")
    connection.execute(
        "INSERT INTO app_sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
        (session_digest(token), user_id, now_utc(), expires_at),
    )
    connection.commit()
    return token, expires_at


def resolve_session(connection, token: str):
    if not token:
        return None
    row = connection.execute(
        """SELECT u.id,u.username,u.display_name,u.active,u.must_change_password
        FROM app_sessions s JOIN app_users u ON u.id=s.user_id
        WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>?""",
        (session_digest(token), now_utc()),
    ).fetchone()
    if not row or not row["active"]:
        return None
    user = dict(row)
    user["permissions"] = permissions_for_user(connection, user["id"])
    user["roles"] = [item[0] for item in connection.execute(
        """SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id=r.id
        WHERE ur.user_id=? ORDER BY r.name""", (user["id"],)
    ).fetchall()]
    return user


def permissions_for_user(connection, user_id: int) -> set[str]:
    allowed = {
        row[0] for row in connection.execute(
            """SELECT DISTINCT rp.permission_code FROM role_permissions rp
            JOIN user_roles ur ON ur.role_id=rp.role_id WHERE ur.user_id=?""",
            (user_id,),
        ).fetchall()
    }
    for row in connection.execute(
        "SELECT permission_code,effect FROM user_permission_overrides WHERE user_id=?",
        (user_id,),
    ).fetchall():
        if row["effect"] == "allow":
            allowed.add(row["permission_code"])
        else:
            allowed.discard(row["permission_code"])
    return allowed


def seed_security_data(connection, admin_username: str = DEFAULT_ADMIN_USERNAME) -> None:
    for code, description in PERMISSIONS.items():
        connection.execute(
            "INSERT INTO permissions(code,description) VALUES(?,?) ON CONFLICT(code) DO NOTHING",
            (code, description),
        )

    role_ids = {}
    for name, description in (
        ("developer", "Full application control"),
        ("supervisor", "View and send bills"),
        ("backup", "Process invoices and handle bills"),
    ):
        created = connection.execute(
            "INSERT INTO roles(name,description) VALUES(?,?) ON CONFLICT(name) DO NOTHING RETURNING id",
            (name, description),
        ).fetchone()
        role_id = created[0] if created else connection.execute(
            "SELECT id FROM roles WHERE name=?", (name,)
        ).fetchone()[0]
        role_ids[name] = role_id
        for code in DEFAULT_ROLE_PERMISSIONS[name]:
            connection.execute(
                "INSERT INTO role_permissions(role_id,permission_code) VALUES(?,?) ON CONFLICT DO NOTHING",
                (role_id, code),
            )

    # The fixed bootstrap identity always retains Developer access and cannot
    # be accidentally demoted or removed by a permission-editor mistake.
    connection.execute(
        """INSERT INTO app_users(username,display_name,password_hash,active,must_change_password,created_at)
        VALUES(?, 'Developer', NULL, 1, 1, ?) ON CONFLICT(username) DO NOTHING""",
        (admin_username.upper(), now_utc()),
    )
    admin = connection.execute(
        "SELECT id FROM app_users WHERE username=?", (admin_username.upper(),)
    ).fetchone()
    if admin:
        connection.execute(
            "INSERT INTO user_roles(user_id,role_id) VALUES(?,?) ON CONFLICT DO NOTHING",
            (admin[0], role_ids["developer"]),
        )
    connection.commit()


def admin_username() -> str:
    import os

    return os.environ.get("TTBILL_BOOTSTRAP_ADMIN_USERNAME", DEFAULT_ADMIN_USERNAME).strip().upper()
