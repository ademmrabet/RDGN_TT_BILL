"""Internal JSON API for the TT Bills Windows desktop client."""
import asyncio
import datetime as dt
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import zipfile
from contextlib import asynccontextmanager
from statistics import median

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.background import BackgroundTask

from . import auth, db
from .mailer import body_for, default_sender, mail_configured, send_email, send_test_email
from .pipeline import export_deductions, process_month, recompute
from .phones import normalize_tunisian_phone
from .reminders import pending_reminders, send_due_reminders


STORAGE_DIR = os.path.abspath(os.environ.get("TTBILL_STORAGE_DIR", "data"))
REMINDER_CHECK_SECONDS = int(os.environ.get("TTBILL_REMINDER_CHECK_SECONDS", "3600"))


def _mail_fernet():
    key = os.environ.get("TTBILL_MAIL_SETTINGS_ENCRYPTION_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="Mailbox settings encryption is not configured on the service.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeError) as error:
        raise HTTPException(status_code=503, detail="The mailbox settings encryption key is invalid.") from error


def _mail_config(connection):
    saved = connection.execute(
        "SELECT setting_value FROM app_settings WHERE setting_key='mail_config'"
    ).fetchone()
    if saved:
        try:
            encrypted = _mail_fernet().decrypt(saved["setting_value"].encode("ascii"))
            return json.loads(encrypted.decode("utf-8"))
        except (InvalidToken, ValueError, UnicodeError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=503, detail="Saved mailbox settings could not be decrypted.") from error
    return {
        "provider": os.environ.get("TTBILL_MAIL_PROVIDER", "smtp").strip().lower(),
        "sender": os.environ.get("TTBILL_SENDER", "").strip(),
        "graph_tenant_id": os.environ.get("TTBILL_GRAPH_TENANT_ID", "").strip(),
        "graph_client_id": os.environ.get("TTBILL_GRAPH_CLIENT_ID", "").strip(),
        "graph_client_secret": os.environ.get("TTBILL_GRAPH_CLIENT_SECRET", ""),
        "smtp_host": os.environ.get("TTBILL_SMTP_HOST", "smtp.gmail.com").strip(),
        "smtp_port": os.environ.get("TTBILL_SMTP_PORT", "587").strip(),
        "smtp_username": os.environ.get("TTBILL_SMTP_USERNAME", "").strip(),
        "smtp_password": os.environ.get("TTBILL_SMTP_PASSWORD", ""),
    }


def _send_reminders_once():
    connection = db.connect(initialize=False)
    try:
        try:
            config = _mail_config(connection)
        except HTTPException as error:
            logging.getLogger("ttbill.reminders").error("Automatic reminders skipped: %s", error.detail)
            return
        if not mail_configured(config):
            return
        result = send_due_reminders(connection, sender=default_sender(config), config=config)
        if result["sent"] or result["failed"]:
            logging.getLogger("ttbill.reminders").info(
                "Reminder check complete: %s sent, %s failed", len(result["sent"]), len(result["failed"])
            )
    finally:
        connection.close()


async def _reminder_scheduler():
    while True:
        try:
            await asyncio.to_thread(_send_reminders_once)
        except Exception:
            logging.getLogger("ttbill.reminders").exception("Automatic reminder run failed")
        await asyncio.sleep(REMINDER_CHECK_SECONDS)


@asynccontextmanager
async def lifespan(_app):
    os.makedirs(STORAGE_DIR, exist_ok=True)
    connection = db.connect()
    connection.close()
    scheduler = asyncio.create_task(_reminder_scheduler())
    try:
        yield
    finally:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="TT Bills internal service",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def get_db():
    connection = db.connect(initialize=False)
    try:
        yield connection
    finally:
        connection.close()


def get_current_user(authorization: str | None = Header(default=None), connection=Depends(get_db)):
    supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    user = auth.resolve_session(connection, supplied)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return user


def require_permission(permission: str):
    def check(user=Depends(get_current_user)):
        if permission not in user["permissions"]:
            raise HTTPException(status_code=403, detail=f"Permission required: {permission}")
        return user
    return check


def require_any_permission(*permissions: str):
    def check(user=Depends(get_current_user)):
        if not any(permission in user["permissions"] for permission in permissions):
            raise HTTPException(status_code=403, detail=f"One of these permissions is required: {', '.join(permissions)}")
        return user
    return check


auth_router = APIRouter(prefix="/api/v1/auth")
router = APIRouter(prefix="/api/v1", dependencies=[Depends(get_current_user)])


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class PasswordSetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    setup_key: str = Field(min_length=1, max_length=512)
    password: str = Field(min_length=12, max_length=1024)


class AppAccountCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    role_names: list[str] = Field(default_factory=list)


class AppAccountUpdate(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    active: bool
    role_names: list[str]
    permission_overrides: dict[str, str] = Field(default_factory=dict)


class RoleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=48, pattern=r"^[a-z][a-z0-9_-]*$")
    description: str = Field(default="", max_length=240)
    permissions: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    description: str = Field(default="", max_length=240)
    permissions: list[str]


class MailSettingsUpdate(BaseModel):
    provider: str = Field(pattern="^(graph|smtp)$")
    sender: str = Field(default="", max_length=254)
    graph_tenant_id: str = Field(default="", max_length=200)
    graph_client_id: str = Field(default="", max_length=200)
    graph_client_secret: str = Field(default="", max_length=4096)
    smtp_host: str = Field(default="smtp.gmail.com", max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(default="", max_length=254)
    smtp_password: str = Field(default="", max_length=4096)


class MailTestRequest(BaseModel):
    recipient: str = Field(min_length=3, max_length=254)

    @field_validator("recipient")
    @classmethod
    def validate_recipient(cls, value):
        value = value.strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid test recipient email address.")
        return value


class DashboardChartCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    metric: str = Field(pattern="^(billed|deductions|private_declared|data_usage|response_rate)$")
    group_by: str = Field(pattern="^(month|user)$")
    aggregation: str = Field(pattern="^(total|median|average)$")
    chart_type: str = Field(pattern="^(bar|line)$")
    per_number: str | None = None

    @model_validator(mode="after")
    def validate_aggregation(self):
        if self.metric == "response_rate" and self.aggregation != "average":
            raise ValueError("Response rate charts use average aggregation.")
        return self


def _issue_password_setup_token(connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    created_at = auth.now_utc()
    expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)).isoformat(timespec="seconds")
    connection.execute(
        "UPDATE password_setup_tokens SET used_at=? WHERE user_id=? AND used_at IS NULL",
        (created_at, user_id),
    )
    connection.execute(
        "INSERT INTO password_setup_tokens(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
        (auth.session_digest(token), user_id, created_at, expires_at),
    )
    return token


def _validate_roles(connection, role_names: list[str]):
    names = sorted({name.strip().lower() for name in role_names if name.strip()})
    if not names:
        raise HTTPException(status_code=422, detail="Assign at least one role to this account.")
    rows = connection.execute(
        f"SELECT id,name FROM roles WHERE name IN ({','.join('?' for _ in names)})", names
    ).fetchall()
    if {row["name"] for row in rows} != set(names):
        raise HTTPException(status_code=422, detail="One or more selected roles do not exist.")
    return rows


def _replace_roles(connection, user_id: int, role_rows):
    connection.execute("DELETE FROM user_roles WHERE user_id=?", (user_id,))
    for role in role_rows:
        connection.execute(
            "INSERT INTO user_roles(user_id,role_id) VALUES(?,?) ON CONFLICT DO NOTHING",
            (user_id, role["id"]),
        )


@auth_router.get("/setup-status")
def setup_status(connection=Depends(get_db)):
    row = connection.execute(
        "SELECT password_hash FROM app_users WHERE username=?", (auth.DEFAULT_ADMIN_USERNAME,)
    ).fetchone()
    return {
        "username": auth.DEFAULT_ADMIN_USERNAME,
        "needs_password_setup": bool(row and not row["password_hash"]),
        "setup_key_configured": bool(os.environ.get("TTBILL_INITIAL_ADMIN_SETUP_KEY")),
    }


@auth_router.post("/setup-password")
def setup_password(payload: PasswordSetupRequest, connection=Depends(get_db)):
    username = payload.username.strip().upper()
    if username == auth.DEFAULT_ADMIN_USERNAME:
        expected = os.environ.get("TTBILL_INITIAL_ADMIN_SETUP_KEY", "")
        if not expected:
            raise HTTPException(status_code=503, detail="Initial admin setup is not enabled on the service.")
        if not hmac.compare_digest(payload.setup_key, expected):
            raise HTTPException(status_code=401, detail="The setup key is invalid.")
        user = connection.execute(
            "SELECT id,password_hash FROM app_users WHERE username=?", (username,)
        ).fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="The initial administrator account is unavailable.")
        if user["password_hash"]:
            raise HTTPException(status_code=409, detail="The initial administrator password is already set.")
        updated = connection.execute(
            "UPDATE app_users SET password_hash=?,must_change_password=0 WHERE id=? AND password_hash IS NULL",
            (auth.hash_password(payload.password), user["id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="The administrator password has already been set.")
    else:
        token_hash = auth.session_digest(payload.setup_key)
        setup = connection.execute(
            """SELECT t.user_id FROM password_setup_tokens t
            JOIN app_users u ON u.id=t.user_id
            WHERE t.token_hash=? AND u.username=? AND u.active=1 AND u.password_hash IS NULL
            AND t.used_at IS NULL AND t.expires_at>?""",
            (token_hash, username, auth.now_utc()),
        ).fetchone()
        if not setup:
            raise HTTPException(status_code=401, detail="The account setup code is invalid or expired.")
        updated = connection.execute(
            "UPDATE app_users SET password_hash=?,must_change_password=0 WHERE id=? AND password_hash IS NULL",
            (auth.hash_password(payload.password), setup["user_id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="This account password has already been set.")
        connection.execute(
            "UPDATE password_setup_tokens SET used_at=? WHERE token_hash=?",
            (auth.now_utc(), token_hash),
        )
    db.log(connection, "set_account_password", username)
    connection.commit()
    return {"configured": True}


@auth_router.post("/login")
def login(payload: LoginRequest, connection=Depends(get_db)):
    username = payload.username.strip().upper()
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=15)).isoformat(timespec="seconds")
    failed_count = connection.execute(
        "SELECT COUNT(*) FROM login_failures WHERE username=? AND attempted_at>?", (username, cutoff)
    ).fetchone()[0]
    if failed_count >= 10:
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Wait 15 minutes and try again.")
    user = connection.execute(
        "SELECT id,username,password_hash,active FROM app_users WHERE username=?", (username,)
    ).fetchone()
    if not user or not user["active"] or not user["password_hash"] or not auth.verify_password(payload.password, user["password_hash"]):
        connection.execute("INSERT INTO login_failures(username,attempted_at) VALUES(?,?)", (username, auth.now_utc()))
        connection.commit()
        if user and user["active"] and not user["password_hash"]:
            raise HTTPException(status_code=428, detail="Password setup is required for this account.")
        raise HTTPException(status_code=401, detail="Username or password is incorrect.")
    connection.execute("DELETE FROM login_failures WHERE username=?", (username,))
    token, expires_at = auth.create_session(connection, user["id"])
    connection.execute("UPDATE app_users SET last_login_at=? WHERE id=?", (auth.now_utc(), user["id"]))
    connection.commit()
    return {"access_token": token, "token_type": "bearer", "expires_at": expires_at}


@auth_router.get("/me")
def current_profile(user=Depends(get_current_user)):
    return {key: value for key, value in user.items() if key not in {"active", "must_change_password"}}


@auth_router.post("/logout")
def logout(authorization: str | None = Header(default=None), connection=Depends(get_db)):
    supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    if supplied:
        connection.execute(
            "UPDATE app_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
            (auth.now_utc(), auth.session_digest(supplied)),
        )
        connection.commit()
    return {"logged_out": True}


@router.get("/admin/permissions", dependencies=[Depends(require_any_permission("roles.manage", "accounts.manage"))])
def permission_catalog():
    return [{"code": code, "description": description} for code, description in auth.PERMISSIONS.items()]


@router.get("/admin/roles", dependencies=[Depends(require_any_permission("roles.manage", "accounts.manage"))])
def list_roles(connection=Depends(get_db)):
    result = []
    for role in connection.execute("SELECT id,name,description FROM roles ORDER BY name").fetchall():
        permissions = [row[0] for row in connection.execute(
            "SELECT permission_code FROM role_permissions WHERE role_id=? ORDER BY permission_code",
            (role["id"],),
        ).fetchall()]
        result.append({"id": role["id"], "name": role["name"],
                       "description": role["description"], "permissions": permissions})
    return result


@router.post("/admin/roles", dependencies=[Depends(require_permission("roles.manage"))])
def create_role(payload: RoleCreate, connection=Depends(get_db)):
    unknown = sorted(set(payload.permissions) - set(auth.PERMISSIONS))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown permissions: {', '.join(unknown)}")
    try:
        role_id = connection.execute(
            "INSERT INTO roles(name,description) VALUES(?,?) RETURNING id",
            (payload.name, payload.description.strip()),
        ).fetchone()[0]
    except Exception as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="A role with that name already exists.") from error
    for permission in set(payload.permissions):
        connection.execute(
            "INSERT INTO role_permissions(role_id,permission_code) VALUES(?,?)",
            (role_id, permission),
        )
    db.log(connection, "create_role", payload.name)
    connection.commit()
    return {"id": role_id, "name": payload.name}


@router.put("/admin/roles/{role_name}", dependencies=[Depends(require_permission("roles.manage"))])
def update_role(role_name: str, payload: RoleUpdate, connection=Depends(get_db)):
    role_name = role_name.strip().lower()
    if role_name in {"developer", "supervisor", "backup"}:
        raise HTTPException(status_code=409, detail="Built-in roles are protected; create a custom role instead.")
    unknown = sorted(set(payload.permissions) - set(auth.PERMISSIONS))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown permissions: {', '.join(unknown)}")
    role = connection.execute("SELECT id FROM roles WHERE name=?", (role_name,)).fetchone()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found.")
    connection.execute("UPDATE roles SET description=? WHERE id=?", (payload.description.strip(), role["id"]))
    connection.execute("DELETE FROM role_permissions WHERE role_id=?", (role["id"],))
    for permission in set(payload.permissions):
        connection.execute(
            "INSERT INTO role_permissions(role_id,permission_code) VALUES(?,?)",
            (role["id"], permission),
        )
    db.log(connection, "update_role", role_name)
    connection.commit()
    return {"saved": True}


@router.delete("/admin/roles/{role_name}", dependencies=[Depends(require_permission("roles.manage"))])
def delete_role(role_name: str, connection=Depends(get_db)):
    role_name = role_name.strip().lower()
    if role_name in {"developer", "supervisor", "backup"}:
        raise HTTPException(status_code=409, detail="Built-in roles cannot be deleted.")
    role = connection.execute("SELECT id FROM roles WHERE name=?", (role_name,)).fetchone()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found.")
    assigned = connection.execute("SELECT 1 FROM user_roles WHERE role_id=? LIMIT 1", (role["id"],)).fetchone()
    if assigned:
        raise HTTPException(status_code=409, detail="Remove this role from all accounts before deleting it.")
    connection.execute("DELETE FROM roles WHERE id=?", (role["id"],))
    db.log(connection, "delete_role", role_name)
    connection.commit()
    return {"deleted": True}


@router.get("/admin/accounts", dependencies=[Depends(require_permission("accounts.manage"))])
def list_app_accounts(connection=Depends(get_db)):
    result = []
    for user in connection.execute(
        "SELECT id,username,display_name,active,password_hash,last_login_at FROM app_users ORDER BY username"
    ).fetchall():
        roles = [row[0] for row in connection.execute(
            "SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id=r.id WHERE ur.user_id=? ORDER BY r.name",
            (user["id"],),
        ).fetchall()]
        overrides = {row["permission_code"]: row["effect"] for row in connection.execute(
            "SELECT permission_code,effect FROM user_permission_overrides WHERE user_id=?",
            (user["id"],),
        ).fetchall()}
        result.append({"id": user["id"], "username": user["username"],
                       "display_name": user["display_name"], "active": bool(user["active"]),
                       "password_configured": bool(user["password_hash"]),
                       "last_login_at": user["last_login_at"], "roles": roles,
                       "permission_overrides": overrides})
    return result


def _role_has_admin_access(connection, role_id: int) -> bool:
    return bool(connection.execute(
        """SELECT 1 FROM role_permissions WHERE role_id=? AND permission_code IN
        ('accounts.manage','roles.manage','mail.settings.manage') LIMIT 1""",
        (role_id,),
    ).fetchone())


@router.post("/admin/accounts", dependencies=[Depends(require_permission("accounts.manage"))])
def create_app_account(payload: AppAccountCreate, connection=Depends(get_db), actor=Depends(get_current_user)):
    username = payload.username.strip().upper()
    if username == auth.DEFAULT_ADMIN_USERNAME:
        raise HTTPException(status_code=409, detail="That username is reserved for the initial Developer account.")
    roles = _validate_roles(connection, payload.role_names)
    if "roles.manage" not in actor["permissions"] and any(
        _role_has_admin_access(connection, role["id"]) for role in roles
    ):
        raise HTTPException(status_code=403, detail="You cannot assign administrative permissions.")
    try:
        user_id = connection.execute(
            """INSERT INTO app_users(username,display_name,password_hash,active,must_change_password,created_at)
            VALUES(?,?,NULL,1,1,?) RETURNING id""",
            (username, payload.display_name.strip(), auth.now_utc()),
        ).fetchone()[0]
    except Exception as error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="An app account with that username already exists.") from error
    _replace_roles(connection, user_id, roles)
    setup_token = _issue_password_setup_token(connection, user_id)
    db.log(connection, "create_app_account", username)
    connection.commit()
    return {"id": user_id, "username": username, "setup_code": setup_token,
            "setup_expires_in_hours": 72}


@router.put("/admin/accounts/{user_id}", dependencies=[Depends(require_permission("accounts.manage"))])
def update_app_account(user_id: int, payload: AppAccountUpdate, connection=Depends(get_db), actor=Depends(get_current_user)):
    user = connection.execute("SELECT id,username FROM app_users WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="App account not found.")
    if user["username"] == auth.DEFAULT_ADMIN_USERNAME or user_id == actor["id"]:
        raise HTTPException(status_code=409, detail="You cannot edit your own account or the protected Developer account here.")
    unknown = sorted(set(payload.permission_overrides) - set(auth.PERMISSIONS))
    invalid_effects = sorted(set(payload.permission_overrides.values()) - {"allow", "deny"})
    if unknown or invalid_effects:
        raise HTTPException(status_code=422, detail="Permission overrides contain an invalid permission or effect.")
    roles = _validate_roles(connection, payload.role_names)
    if "roles.manage" not in actor["permissions"]:
        if any(_role_has_admin_access(connection, role["id"]) for role in roles):
            raise HTTPException(status_code=403, detail="You cannot assign administrative permissions.")
        restricted = {"accounts.manage", "roles.manage", "mail.settings.manage"}
        if any(payload.permission_overrides.get(code) == "allow" for code in restricted):
            raise HTTPException(status_code=403, detail="You cannot grant administrator access.")
    connection.execute(
        "UPDATE app_users SET display_name=?,active=? WHERE id=?",
        (payload.display_name.strip(), int(payload.active), user_id),
    )
    _replace_roles(connection, user_id, roles)
    connection.execute("DELETE FROM user_permission_overrides WHERE user_id=?", (user_id,))
    for code, effect in payload.permission_overrides.items():
        connection.execute(
            "INSERT INTO user_permission_overrides(user_id,permission_code,effect) VALUES(?,?,?)",
            (user_id, code, effect),
        )
    db.log(connection, "update_app_account", user["username"])
    connection.commit()
    return {"saved": True}


@router.post("/admin/accounts/{user_id}/setup-code", dependencies=[Depends(require_permission("accounts.manage"))])
def reset_account_setup_code(user_id: int, connection=Depends(get_db)):
    user = connection.execute("SELECT id,username,active FROM app_users WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="App account not found.")
    if user["username"] == auth.DEFAULT_ADMIN_USERNAME:
        raise HTTPException(status_code=409, detail="Use the server bootstrap procedure to reset the Developer account.")
    if not user["active"]:
        raise HTTPException(status_code=409, detail="Enable this account before issuing a password setup code.")
    now = auth.now_utc()
    connection.execute("UPDATE app_users SET password_hash=NULL,must_change_password=1 WHERE id=?", (user_id,))
    connection.execute("UPDATE app_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (now, user_id))
    token = _issue_password_setup_token(connection, user_id)
    db.log(connection, "reset_account_password", user["username"])
    connection.commit()
    return {"username": user["username"], "setup_code": token, "setup_expires_in_hours": 72}


def _public_mail_config(config):
    return {
        "provider": config.get("provider", "smtp"),
        "sender": config.get("sender") or default_sender(config),
        "graph_tenant_id": config.get("graph_tenant_id", ""),
        "graph_client_id": config.get("graph_client_id", ""),
        "has_graph_secret": bool(config.get("graph_client_secret")),
        "smtp_host": config.get("smtp_host", "smtp.gmail.com"),
        "smtp_port": int(config.get("smtp_port") or 587),
        "smtp_username": config.get("smtp_username", ""),
        "has_smtp_password": bool(config.get("smtp_password")),
        "configured": mail_configured(config),
    }


@router.get("/admin/mail-settings", dependencies=[Depends(require_permission("mail.settings.manage"))])
def get_mail_settings(connection=Depends(get_db)):
    return _public_mail_config(_mail_config(connection))


@router.put("/admin/mail-settings", dependencies=[Depends(require_permission("mail.settings.manage"))])
def update_mail_settings(payload: MailSettingsUpdate, connection=Depends(get_db), actor=Depends(get_current_user)):
    config = payload.model_dump()
    previous = _mail_config(connection)
    for key in ("graph_client_secret", "smtp_password"):
        if not config[key]:
            config[key] = previous.get(key, "")
    if not config["sender"]:
        config["sender"] = default_sender(config)
    for key in ("sender", "smtp_username"):
        value = config[key]
        if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value.strip()):
            raise HTTPException(status_code=422, detail=f"Enter a valid email address for {key.replace('_', ' ')}.")
    ciphertext = _mail_fernet().encrypt(json.dumps(config, separators=(",", ":")).encode("utf-8")).decode("ascii")
    connection.execute(
        """INSERT INTO app_settings(setting_key,setting_value,updated_at) VALUES('mail_config',?,?)
        ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_at=excluded.updated_at""",
        (ciphertext, auth.now_utc()),
    )
    db.log(connection, "update_mail_settings", actor["username"])
    connection.commit()
    return _public_mail_config(config)


@router.post("/admin/mail-settings/test", dependencies=[Depends(require_permission("mail.settings.manage"))])
def test_mail_settings(payload: MailTestRequest, connection=Depends(get_db)):
    config = _mail_config(connection)
    try:
        send_test_email(payload.recipient, config)
    except Exception as error:
        logging.getLogger(__name__).warning("Mailbox test delivery failed (%s)", type(error).__name__)
        raise HTTPException(status_code=502, detail=f"Test email could not be sent: {error}") from error
    db.log(connection, "test_mail_settings", payload.recipient)
    connection.commit()
    return {"sent": True, "recipient": payload.recipient}


class ActiveDates(BaseModel):
    active: bool = True
    active_from: str | None = None
    inactive_from: str | None = None

    @field_validator("active_from", "inactive_from")
    @classmethod
    def validate_iso_date(cls, value):
        if value is None:
            return value
        try:
            parsed = dt.date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("Active dates must use YYYY-MM-DD format.") from error
        if parsed.isoformat() != value:
            raise ValueError("Active dates must use YYYY-MM-DD format.")
        return value

    @model_validator(mode="after")
    def validate_date_range(self):
        if self.active_from and self.inactive_from and self.inactive_from < self.active_from:
            raise ValueError("The last active day cannot be before the active-from date.")
        return self


class StaffUpdate(ActiveDates):
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    is_manager: bool = False
    manager_title: str | None = None
    phone: str | None = Field(default=None, max_length=40)
    plan: str | None = Field(default=None, max_length=120)
    internet_allocated_gb: float | None = Field(default=None, ge=0, le=100000)
    call_minutes_allocated: float | None = Field(default=None, ge=0, le=1000000)
    employment_start_month: int | None = Field(default=None, ge=1, le=12)
    employment_start_year: int | None = Field(default=None, ge=1900, le=2200)
    pdf_name_override: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def normalize_name_fields(self):
        first_name = (self.first_name or "").strip()
        last_name = (self.last_name or "").strip()
        if first_name or last_name:
            if not first_name or not last_name:
                raise ValueError("Enter both a first name and a last name.")
            self.first_name = first_name
            self.last_name = last_name
            self.name = f"{first_name} {last_name}"
        elif self.name and self.name.strip():
            self.name = self.name.strip()
            parts = self.name.split(maxsplit=1)
            self.first_name = parts[0]
            self.last_name = parts[1] if len(parts) > 1 else ""
        else:
            raise ValueError("Enter both a first name and a last name.")
        if self.is_manager:
            titles = {"mr": "MR.", "mr.": "MR.", "mme": "Mme.", "mme.": "Mme."}
            title_key = (self.manager_title or "").strip().casefold()
            if title_key not in titles:
                raise ValueError("Select MR. or Mme. for this manager.")
            self.manager_title = titles[title_key]
        else:
            self.manager_title = None
        if self.pdf_name_override is not None:
            self.pdf_name_override = self.pdf_name_override.strip() or None
        if (self.employment_start_month is None) != (self.employment_start_year is None):
            raise ValueError("Choose both the employment start month and year.")
        if self.employment_start_month is not None:
            self.active_from = f"{self.employment_start_year:04d}-{self.employment_start_month:02d}-01"
        elif self.active_from:
            parsed_start = dt.date.fromisoformat(self.active_from)
            self.employment_start_month = parsed_start.month
            self.employment_start_year = parsed_start.year
        if self.active_from and self.inactive_from and self.inactive_from < self.active_from:
            raise ValueError("The last active day cannot be before the employment start month.")
        if not self.phone and any(value is not None for value in (
            self.plan, self.internet_allocated_gb, self.call_minutes_allocated
        )):
            raise ValueError("Enter a professional phone number before adding its plan or allowances.")
        return self


class LineUpdate(ActiveDates):
    plan: str | None = None
    per_number: str | None = None
    display_name: str
    file_tag: str | None = None
    file_label: str | None = None
    internet_allocated_gb: float | None = Field(default=None, ge=0, le=100000)
    call_minutes_allocated: float | None = Field(default=None, ge=0, le=1000000)

    @model_validator(mode="after")
    def require_deactivation_date(self):
        if not self.active and not self.inactive_from:
            raise ValueError("Set the last active day before marking this line inactive.")
        return self


class DeclarationUpdate(BaseModel):
    replied_at: str | None = None
    declared_voice: float | None = Field(default=None, ge=0)
    note: str | None = None

    @field_validator("replied_at")
    @classmethod
    def validate_reply_date(cls, value):
        if value is None:
            return value
        try:
            parsed = dt.date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("Reply date must use YYYY-MM-DD format.") from error
        if parsed.isoformat() != value:
            raise ValueError("Reply date must use YYYY-MM-DD format.")
        return value


class SendBillRequest(BaseModel):
    format: str = Field(default="standard", pattern="^(standard|highlighted)$")


class TransmissionDate(BaseModel):
    sent_at: dt.date


@app.get("/healthz")
def healthz():
    connection = None
    try:
        connection = db.connect(initialize=False)
        connection.execute("SELECT 1").fetchone()
    except Exception as error:
        raise HTTPException(status_code=503, detail="Database is unavailable.") from error
    finally:
        if connection is not None:
            connection.close()
    return {"status": "ok"}


@router.get("/years", dependencies=[Depends(require_permission("dashboard.view"))])
def years(connection=Depends(get_db)):
    found = {int(month[:4]) for month in db.available_months(connection)}
    return sorted(found, reverse=True)


@router.get("/dashboard/{year}", dependencies=[Depends(require_permission("dashboard.view"))])
def dashboard(year: int, connection=Depends(get_db)):
    months = [month for month in db.available_months(connection) if month.startswith(str(year))]
    records = []
    for month in months:
        recompute(connection, month)
        records.extend(dict(row) for row in db.month_view(connection, month))
    if not records:
        return {
            "year": year, "processed_line_months": 0, "median_expected_recovery": 0,
            "median_billed": 0, "total_to_deduct": 0, "private_declared": 0, "response_rate": 0,
            "median_data_usage": None, "total_billed": 0, "users": [], "monthly": [],
        }

    sent = [row for row in records if row.get("sent_at")]
    answered = [row for row in sent if row.get("replied_at")]
    deductions = [float(row.get("P") or 0) for row in records]
    data_usage = [float(row["H"]) for row in records if row.get("H") is not None]
    total_billed = sum(float(row.get("G") or 0) for row in records)
    private_declared = sum(
        float(row.get("declared_voice") or 0) for row in records if row.get("replied_at")
    )

    by_user = {}
    by_month = {}
    for row in records:
        key = (row.get("per_number"), row.get("staff_name") or row.get("display_name"))
        month_key = (key[0], key[1], row["month"])
        user = by_user.setdefault(key, {
            "per_number": key[0], "staff_name": key[1], "months": set(), "billed": [],
            "deductions": [], "private": 0.0, "data": [], "replies": 0, "sent": 0,
        })
        month_row = by_month.setdefault(month_key, {
            "per_number": key[0], "staff_name": key[1], "month": row["month"],
            "billed": 0.0, "deduction": 0.0, "private": 0.0, "data_usage": 0.0,
            "replies": 0, "sent": 0,
        })
        user["months"].add(row["month"])
        month_row["billed"] += float(row.get("G") or 0)
        month_row["deduction"] += float(row.get("P") or 0)
        month_row["data_usage"] += float(row.get("H") or 0)
        if row.get("replied_at"):
            month_row["private"] += float(row.get("declared_voice") or 0)
        if row.get("sent_at"):
            month_row["sent"] += 1
        if row.get("sent_at") and row.get("replied_at"):
            month_row["replies"] += 1

    for month_row in by_month.values():
        user = by_user[(month_row["per_number"], month_row["staff_name"])]
        user["billed"].append(month_row["billed"])
        user["deductions"].append(month_row["deduction"])
        user["private"] += month_row["private"]
        user["data"].append(month_row["data_usage"])
        user["replies"] += month_row["replies"]
        user["sent"] += month_row["sent"]

    users = []
    for user in by_user.values():
        users.append({
            "per_number": user["per_number"],
            "staff_name": user["staff_name"],
            "months_billed": len(user["months"]),
            "billed_total": sum(user["billed"]),
            "median_monthly_bill": median(user["billed"]) if user["billed"] else 0,
            "min_monthly_bill": min(user["billed"]) if user["billed"] else 0,
            "max_monthly_bill": max(user["billed"]) if user["billed"] else 0,
            "deduction_total": sum(user["deductions"]),
            "min_monthly_deduction": min(user["deductions"]) if user["deductions"] else 0,
            "max_monthly_deduction": max(user["deductions"]) if user["deductions"] else 0,
            "private_declared": user["private"],
            "median_data_usage": median(user["data"]) if user["data"] else None,
            "min_data_usage": min(user["data"]) if user["data"] else None,
            "max_data_usage": max(user["data"]) if user["data"] else None,
            "response_rate": user["replies"] / user["sent"] * 100 if user["sent"] else 0,
        })
    monthly = {}
    for row in records:
        item = monthly.setdefault(row["month"], {"month": row["month"], "billed": 0.0, "deductions": 0.0})
        item["billed"] += float(row.get("G") or 0)
        item["deductions"] += float(row.get("P") or 0)
    return {
        "year": year,
        "processed_line_months": len(records),
        "median_expected_recovery": median(deductions),
        "median_billed": median([float(row.get("G") or 0) for row in records]),
        "total_to_deduct": sum(deductions),
        "private_declared": private_declared,
        "response_rate": len(answered) / len(sent) * 100 if sent else 0,
        "median_data_usage": median(data_usage) if data_usage else None,
        "total_billed": total_billed,
        "users": sorted(users, key=lambda item: (item["staff_name"] or "", item["per_number"] or "")),
        "monthly": [monthly[key] for key in sorted(monthly)],
    }


def _chart_points(connection, year, metric, group_by, aggregation, per_number=None):
    months = [month for month in db.available_months(connection) if month.startswith(str(year))]
    records = []
    for month in months:
        recompute(connection, month)
        for source in db.month_view(connection, month):
            row = dict(source)
            if per_number and row.get("per_number") != per_number:
                continue
            if metric == "response_rate":
                if not row.get("sent_at"):
                    continue
                value = 100.0 if row.get("replied_at") else 0.0
            else:
                key = {"billed": "G", "deductions": "P", "private_declared": "declared_voice", "data_usage": "H"}[metric]
                value = float(row.get(key) or 0)
                if metric == "private_declared" and not row.get("replied_at"):
                    value = 0.0
            row["_chart_value"] = value
            records.append(row)

    grouped = {}
    for row in records:
        if group_by == "month":
            key = row["month"]
            label = key
        else:
            key = row.get("per_number") or row.get("phone") or row.get("display_name") or "Unknown"
            person = row.get("staff_name") or row.get("display_name") or "Unassigned"
            label = f"{person} · {row.get('phone', key)}"
        grouped.setdefault(key, {"label": label, "values": []})["values"].append(row["_chart_value"])

    points = []
    for group in grouped.values():
        values = group["values"]
        if aggregation == "total":
            result = sum(values)
        elif aggregation == "median":
            result = median(values)
        else:
            result = sum(values) / len(values) if values else 0
        points.append({"label": group["label"], "value": round(result, 3)})
    return sorted(points, key=lambda point: point["label"])


@router.get("/dashboard-charts", dependencies=[Depends(require_permission("dashboard.charts.manage"))])
def list_dashboard_charts(connection=Depends(get_db), user=Depends(get_current_user)):
    return [dict(row) for row in connection.execute(
        """SELECT id,title,metric,group_by,aggregation,chart_type,per_number
        FROM dashboard_charts WHERE user_id=? ORDER BY id""", (user["id"],)
    ).fetchall()]


@router.post("/dashboard-charts", dependencies=[Depends(require_permission("dashboard.charts.manage"))])
def create_dashboard_chart(payload: DashboardChartCreate, connection=Depends(get_db), user=Depends(get_current_user)):
    if payload.per_number:
        staff = connection.execute("SELECT 1 FROM staff WHERE per_number=?", (payload.per_number,)).fetchone()
        if not staff:
            raise HTTPException(status_code=422, detail="The selected staff member was not found.")
    chart_id = connection.execute(
        """INSERT INTO dashboard_charts(user_id,title,metric,group_by,aggregation,chart_type,per_number,created_at)
        VALUES(?,?,?,?,?,?,?,?) RETURNING id""",
        (user["id"], payload.title.strip(), payload.metric, payload.group_by,
         payload.aggregation, payload.chart_type, payload.per_number, auth.now_utc()),
    ).fetchone()[0]
    connection.commit()
    return {"id": chart_id}


@router.delete("/dashboard-charts/{chart_id}", dependencies=[Depends(require_permission("dashboard.charts.manage"))])
def delete_dashboard_chart(chart_id: int, connection=Depends(get_db), user=Depends(get_current_user)):
    result = connection.execute("DELETE FROM dashboard_charts WHERE id=? AND user_id=?", (chart_id, user["id"]))
    if result.rowcount != 1:
        raise HTTPException(status_code=404, detail="Chart not found.")
    connection.commit()
    return {"deleted": True}


@router.get("/dashboard-charts/{chart_id}/data", dependencies=[Depends(require_permission("dashboard.view"))])
def dashboard_chart_data(chart_id: int, year: int, connection=Depends(get_db), user=Depends(get_current_user)):
    chart = connection.execute(
        "SELECT * FROM dashboard_charts WHERE id=? AND user_id=?", (chart_id, user["id"])
    ).fetchone()
    if not chart:
        raise HTTPException(status_code=404, detail="Chart not found.")
    return {"chart": dict(chart), "points": _chart_points(
        connection, year, chart["metric"], chart["group_by"], chart["aggregation"], chart["per_number"]
    )}


@router.get("/directory", dependencies=[Depends(require_permission("directory.view"))])
def directory(connection=Depends(get_db)):
    staff_rows = connection.execute(
        """SELECT per_number,name,first_name,last_name,email,is_manager,manager_title,active,
        active_from,inactive_from,directory_added_at,employment_start_month,employment_start_year,pdf_name_override
        FROM staff ORDER BY name,per_number"""
    ).fetchall()
    line_rows = connection.execute(
        """SELECT phone,plan,per_number,display_name,file_tag,file_label,active,active_from,inactive_from,
        internet_allocated_gb,call_minutes_allocated
        FROM lines ORDER BY display_name,phone"""
    ).fetchall()
    return {"staff": [dict(row) for row in staff_rows], "lines": [dict(row) for row in line_rows]}


@router.put("/staff/{per_number}", dependencies=[Depends(require_permission("staff.manage"))])
def update_staff(per_number: str, payload: StaffUpdate, connection=Depends(get_db)):
    existing_staff = connection.execute(
        "SELECT active,inactive_from FROM staff WHERE per_number=? FOR UPDATE", (per_number,)
    ).fetchone()
    today = dt.date.today().isoformat()
    inactive_from = payload.inactive_from
    if payload.active:
        inactive_from = None
    elif not inactive_from:
        inactive_from = (
            existing_staff["inactive_from"]
            if existing_staff is not None and not existing_staff["active"] and existing_staff["inactive_from"]
            else today
        )

    normalized_phone = None
    stored_phone = None
    existing_line = None
    if payload.phone:
        try:
            normalized_phone = normalize_tunisian_phone(payload.phone)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        matches = []
        for line in connection.execute("SELECT phone,per_number FROM lines").fetchall():
            try:
                if normalize_tunisian_phone(line["phone"]) == normalized_phone:
                    matches.append(line)
            except ValueError:
                continue
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail="Duplicate saved entries resolve to this phone number.")
        existing_line = matches[0] if matches else None
        stored_phone = existing_line["phone"] if existing_line else normalized_phone
        if existing_line and existing_line["per_number"] not in (None, per_number):
            raise HTTPException(status_code=409, detail="This phone number is assigned to another user.")
        other_line = connection.execute(
            "SELECT phone FROM lines WHERE per_number=? AND phone<>? ORDER BY phone LIMIT 1",
            (per_number, stored_phone),
        ).fetchone()
        if other_line:
            raise HTTPException(
                status_code=409,
                detail=f"This user already has number {other_line['phone']}. Keep it in the form or reassign it first.",
            )

    connection.execute(
        """INSERT INTO staff(per_number,name,first_name,last_name,email,is_manager,manager_title,active,
        active_from,inactive_from,employment_start_month,employment_start_year,pdf_name_override)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(per_number) DO UPDATE SET name=excluded.name,
        first_name=excluded.first_name,last_name=excluded.last_name,email=excluded.email,
        is_manager=excluded.is_manager,manager_title=excluded.manager_title,
        active=excluded.active,active_from=excluded.active_from,
        inactive_from=excluded.inactive_from,employment_start_month=excluded.employment_start_month,
        employment_start_year=excluded.employment_start_year,pdf_name_override=excluded.pdf_name_override""",
        (per_number, payload.name, payload.first_name, payload.last_name, payload.email,
         int(payload.is_manager), payload.manager_title, int(payload.active), payload.active_from, inactive_from,
         payload.employment_start_month, payload.employment_start_year, payload.pdf_name_override),
    )
    if stored_phone:
        line_display_name = f"{payload.first_name} {payload.last_name}".strip()
        file_label = (payload.last_name or "").upper() or None
        if existing_line:
            connection.execute(
                """UPDATE lines SET plan=?,per_number=?,display_name=?,file_label=COALESCE(file_label,?),
                active=?,inactive_from=?,internet_allocated_gb=?,call_minutes_allocated=? WHERE phone=?""",
                (payload.plan, per_number, line_display_name, file_label, int(payload.active), inactive_from,
                 payload.internet_allocated_gb, payload.call_minutes_allocated, stored_phone),
            )
        else:
            connection.execute(
                """INSERT INTO lines(phone,plan,per_number,display_name,file_tag,file_label,active,active_from,
                inactive_from,internet_allocated_gb,call_minutes_allocated)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (stored_phone, payload.plan, per_number, line_display_name, "main", file_label,
                 int(payload.active), today, inactive_from, payload.internet_allocated_gb,
                 payload.call_minutes_allocated),
            )
    db.log(connection, "edit_staff", per_number)
    connection.commit()
    return {"saved": True, "phone": normalized_phone}


@router.put("/lines/{phone}", dependencies=[Depends(require_permission("lines.manage"))])
def update_line(phone: str, payload: LineUpdate, connection=Depends(get_db)):
    try:
        normalized_phone = normalize_tunisian_phone(phone)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    matches = []
    for line in connection.execute("SELECT phone FROM lines").fetchall():
        try:
            if normalize_tunisian_phone(line["phone"]) == normalized_phone:
                matches.append(line["phone"])
        except ValueError:
            continue
    if len(matches) > 1:
        raise HTTPException(
            status_code=409,
            detail="More than one saved entry uses this phone number. Delete the duplicate entries first.",
        )
    stored_phone = matches[0] if matches else normalized_phone
    if payload.per_number:
        existing = connection.execute(
            "SELECT per_number FROM staff WHERE per_number=? FOR UPDATE", (payload.per_number,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=400, detail="Add the staff member before assigning a line.")
        other_number = connection.execute(
            "SELECT phone FROM lines WHERE per_number=? AND phone<>? ORDER BY phone LIMIT 1",
            (payload.per_number, stored_phone),
        ).fetchone()
        if other_number:
            raise HTTPException(
                status_code=409,
                detail=f"This user already has number {other_number['phone']}. "
                "Remove that number before assigning another.",
            )
    connection.execute(
        """INSERT INTO lines(phone,plan,per_number,display_name,file_tag,file_label,active,active_from,inactive_from)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(phone) DO UPDATE SET plan=excluded.plan,
        per_number=excluded.per_number,display_name=excluded.display_name,file_tag=excluded.file_tag,
        file_label=excluded.file_label,active=excluded.active,active_from=excluded.active_from,
        inactive_from=excluded.inactive_from""",
        (stored_phone, payload.plan, payload.per_number, payload.display_name, payload.file_tag,
         payload.file_label, int(payload.active), payload.active_from, payload.inactive_from),
    )
    db.log(connection, "edit_line", stored_phone)
    connection.commit()
    return {"saved": True, "phone": normalized_phone}


@router.delete("/lines/{phone}", dependencies=[Depends(require_permission("lines.manage"))])
def delete_line(phone: str, connection=Depends(get_db)):
    line = connection.execute("SELECT phone FROM lines WHERE phone=?", (phone,)).fetchone()
    if line is None:
        try:
            normalized_phone = normalize_tunisian_phone(phone)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        matches = []
        for row in connection.execute("SELECT phone FROM lines").fetchall():
            try:
                if normalize_tunisian_phone(row["phone"]) == normalized_phone:
                    matches.append(row["phone"])
            except ValueError:
                continue
        if len(matches) > 1:
            raise HTTPException(
                status_code=409,
                detail="More than one saved entry uses this phone number. "
                "Contact an administrator to clean up the duplicate records.",
            )
        if not matches:
            raise HTTPException(status_code=404, detail="That phone number is not registered.")
        phone = matches[0]
    processed = connection.execute("SELECT 1 FROM line_bills WHERE phone=? LIMIT 1", (phone,)).fetchone()
    if processed:
        raise HTTPException(
            status_code=409,
            detail="This number has processed bill history and cannot be deleted. "
            "Keep its record so past bills remain available.",
        )
    connection.execute("DELETE FROM lines WHERE phone=?", (phone,))
    db.log(connection, "delete_line", phone)
    connection.commit()
    return {"deleted": True, "phone": phone}


@router.post("/process-month", dependencies=[Depends(require_permission("invoices.process"))])
async def process_invoice_month(
    month: str = Form(...),
    files: list[UploadFile] = File(...),
    connection=Depends(get_db),
):
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="Enter the billing month in YYYY-MM format.")
    if len(files) != 2:
        raise HTTPException(status_code=400, detail="Upload exactly two TT invoice PDFs.")
    with tempfile.TemporaryDirectory(prefix="ttbill_upload_") as temp_dir:
        paths = []
        for index, uploaded in enumerate(files):
            content = await uploaded.read()
            if not content.startswith(b"%PDF"):
                raise HTTPException(status_code=400, detail=f"{uploaded.filename} is not a PDF file.")
            path = os.path.join(temp_dir, f"invoice_{index + 1}.pdf")
            with open(path, "wb") as target:
                target.write(content)
            paths.append(path)
        output_dir = os.path.join(STORAGE_DIR, "output", month)
        try:
            report = process_month(connection, month, paths, output_dir)
            recompute(connection, month)
            return report
        except Exception as error:
            expected_error = isinstance(error, (ValueError, OSError, RuntimeError))
            if not expected_error:
                logging.getLogger(__name__).exception(
                    "Unexpected invoice processing failure for month %s", month
                )
            connection.rollback()
            detail = str(error) if expected_error else (
                f"Invoice processing failed ({type(error).__name__}). Check the service log."
            )
            raise HTTPException(status_code=422, detail=detail) from error


@router.get("/months", dependencies=[Depends(require_permission("bills.view"))])
def months(connection=Depends(get_db)):
    return db.available_months(connection)


@router.get("/bills", dependencies=[Depends(require_permission("bills.view"))])
def bills(month: str, connection=Depends(get_db)):
    rows = db.month_view(connection, month)
    result = []
    for row in rows:
        item = dict(row)
        item.pop("pdf_path", None)
        item.pop("pdf_alt_path", None)
        for key in ("line_active_from", "line_inactive_from", "staff_active_from", "staff_inactive_from"):
            item.pop(key, None)
        item["email_preview"] = body_for(item, month)
        result.append(item)
    return result


@router.get("/bills/archive", dependencies=[Depends(require_permission("bills.download"))])
def bills_archive(month: str, format: str = "standard", connection=Depends(get_db)):
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="Enter a billing month in YYYY-MM format.")
    if format not in {"standard", "highlighted"}:
        raise HTTPException(status_code=400, detail="Format must be standard or highlighted.")

    rows = db.month_view(connection, month)
    if not rows:
        raise HTTPException(status_code=404, detail="No processed bills were found for this month.")

    entries = []
    missing = 0
    seen_names = set()
    folder_name = f"{month}_bills_{format}"
    for row in rows:
        path = row["pdf_alt_path"] if format == "highlighted" else row["pdf_path"]
        if not path or not os.path.isfile(path):
            missing += 1
            continue
        file_name = os.path.basename(str(path).replace("\\", "/"))
        if not file_name or file_name in {".", ".."}:
            missing += 1
            continue
        arcname = f"{folder_name}/{file_name}"
        if arcname.casefold() in seen_names:
            stem, extension = os.path.splitext(file_name)
            unique_stem = f"{stem}_{row['phone']}"
            file_name = f"{unique_stem}{extension}"
            arcname = f"{folder_name}/{file_name}"
            counter = 2
            while arcname.casefold() in seen_names:
                file_name = f"{unique_stem}_{counter}{extension}"
                arcname = f"{folder_name}/{file_name}"
                counter += 1
        seen_names.add(arcname.casefold())
        entries.append((path, arcname))
    if missing:
        raise HTTPException(
            status_code=409,
            detail=f"{missing} PDF(s) are missing. Reprocess {month} before downloading the complete archive.",
        )

    temporary = tempfile.NamedTemporaryFile(prefix="ttbill_bills_", suffix=".zip", delete=False)
    archive_path = temporary.name
    temporary.close()
    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for path, arcname in entries:
                archive.write(path, arcname=arcname)
    except Exception:
        try:
            os.remove(archive_path)
        except OSError:
            pass
        raise

    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=f"{month}_bills_{format}.zip",
        background=BackgroundTask(os.remove, archive_path),
    )


@router.get("/bills/{line_bill_id}/pdf", dependencies=[Depends(require_permission("bills.download"))])
def bill_pdf(line_bill_id: int, format: str = "standard", connection=Depends(get_db)):
    if format not in {"standard", "highlighted"}:
        raise HTTPException(status_code=400, detail="Format must be standard or highlighted.")
    row = connection.execute(
        "SELECT pdf_path,pdf_alt_path,phone FROM line_bills WHERE id=?", (line_bill_id,)
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bill not found.")
    path = row["pdf_alt_path"] if format == "highlighted" else row["pdf_path"]
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="PDF is missing; reprocess the invoice month.")
    return FileResponse(path, media_type="application/pdf", filename=os.path.basename(path))


@router.post("/bills/{line_bill_id}/send", dependencies=[Depends(require_permission("bills.send"))])
def send_bill(line_bill_id: int, payload: SendBillRequest, connection=Depends(get_db)):
    row = connection.execute(
        """SELECT lb.*, l.display_name, COALESCE(lb.owner_per_number,l.per_number) AS per_number,
        s.name AS staff_name,s.email,s.is_manager FROM line_bills lb
        JOIN lines l ON l.phone=lb.phone
        LEFT JOIN staff s ON s.per_number=COALESCE(lb.owner_per_number,l.per_number)
        WHERE lb.id=?""",
        (line_bill_id,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bill not found.")
    if not row["email"]:
        raise HTTPException(status_code=422, detail="No email address is recorded for this user.")
    mail_settings = _mail_config(connection)
    if not mail_configured(mail_settings):
        raise HTTPException(status_code=503, detail="Email delivery is not configured for the selected provider.")
    pdf_path = row["pdf_alt_path"] if payload.format == "highlighted" else row["pdf_path"]
    if not pdf_path or not os.path.isfile(pdf_path):
        raise HTTPException(status_code=404, detail="PDF is missing; reprocess the invoice month.")
    month = row["month"]
    try:
        send_email(row, month, sender=default_sender(mail_settings), pdf_path=pdf_path, config=mail_settings)
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"Email was not confirmed as sent: {error}") from error
    sent_at = dt.date.today().isoformat()
    connection.execute(
        """INSERT INTO declarations(line_bill_id,sent_at) VALUES(?,?)
        ON CONFLICT(line_bill_id) DO UPDATE SET sent_at=excluded.sent_at,
        reminder_sent_at=NULL,reminder_attempted_at=NULL,reminder_error=NULL""",
        (line_bill_id, sent_at),
    )
    db.log(connection, "send_bill", f"{line_bill_id}:{row['email']}")
    connection.commit()
    return {"sent": True, "sent_at": sent_at}


@router.post("/bills/{line_bill_id}/transmission", dependencies=[Depends(require_permission("transmissions.record"))])
def record_transmission(line_bill_id: int, payload: TransmissionDate, connection=Depends(get_db)):
    exists = connection.execute("SELECT id FROM line_bills WHERE id=?", (line_bill_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail="Bill not found.")
    sent_at = payload.sent_at.isoformat()
    connection.execute(
        """INSERT INTO declarations(line_bill_id,sent_at) VALUES(?,?)
        ON CONFLICT(line_bill_id) DO UPDATE SET sent_at=excluded.sent_at,
        reminder_sent_at=NULL,reminder_attempted_at=NULL,reminder_error=NULL""",
        (line_bill_id, sent_at),
    )
    db.log(connection, "record_transmission", f"{line_bill_id}:{sent_at}")
    connection.commit()
    return {"sent_at": sent_at}


@router.put("/bills/{line_bill_id}/declaration", dependencies=[Depends(require_permission("declarations.manage"))])
def save_declaration(line_bill_id: int, payload: DeclarationUpdate, connection=Depends(get_db)):
    row = connection.execute("SELECT month FROM line_bills WHERE id=?", (line_bill_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bill not found.")
    connection.execute(
        """INSERT INTO declarations(line_bill_id,replied_at,declared_voice,note) VALUES(?,?,?,?)
        ON CONFLICT(line_bill_id) DO UPDATE SET replied_at=excluded.replied_at,
        declared_voice=excluded.declared_voice,note=excluded.note""",
        (line_bill_id, payload.replied_at, payload.declared_voice, payload.note),
    )
    recompute(connection, row["month"])
    db.log(connection, "reply", str(line_bill_id))
    connection.commit()
    return {"saved": True}


@router.get("/deductions/{month}/export", dependencies=[Depends(require_permission("deductions.export"))])
def deductions_export(month: str, connection=Depends(get_db)):
    path = os.path.join(STORAGE_DIR, "output", month, f"Deductions_{month}.xlsx")
    export_deductions(connection, month, path)
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        filename=os.path.basename(path))


@router.get("/reminders", dependencies=[Depends(require_permission("reminders.view"))])
def reminders(connection=Depends(get_db)):
    result = []
    for row in pending_reminders(connection, include_recent_failures=True):
        item = dict(row)
        item.pop("pdf_path", None)
        item.pop("pdf_alt_path", None)
        for key in ("line_active_from", "line_inactive_from", "staff_active_from", "staff_inactive_from"):
            item.pop(key, None)
        result.append(item)
    return result


@router.post("/reminders/send", dependencies=[Depends(require_permission("reminders.send"))])
def reminders_send(connection=Depends(get_db)):
    mail_settings = _mail_config(connection)
    if not mail_configured(mail_settings):
        raise HTTPException(status_code=503, detail="Email delivery is not configured for the selected provider.")
    return send_due_reminders(connection, sender=default_sender(mail_settings), config=mail_settings)


app.include_router(auth_router)
app.include_router(router)
