"""Native Windows client for the TT Bills internal API."""
from __future__ import annotations

import os
import hashlib
import hmac
from ipaddress import ip_address
import subprocess
import sys
import tempfile
from datetime import date
from urllib.parse import quote, urlsplit

import truststore

truststore.inject_into_ssl()

import fitz
import requests
from ttbill.auth import DEFAULT_ADMIN_USERNAME
from ttbill.phones import format_tunisian_phone, normalize_tunisian_phone
from PySide6.QtCore import QDate, QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QSpinBox, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)


APP_NAME = "TT Bills"
GITHUB_REPOSITORY = "ademmrabet/RDGN_TT_BILL"
DEFAULT_URLS = {"Production": "http://127.0.0.1:8000"}


def valid_production_url(value: str) -> bool:
    parsed = urlsplit(value.strip())
    if not parsed.netloc or not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.scheme == "https":
        return True
    if parsed.scheme != "http":
        return False
    host = parsed.hostname.casefold()
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False
try:
    from build_version import APP_VERSION
except ImportError:
    APP_VERSION = "0.1.0"


def resource_path(relative_path: str) -> str:
    base_path = getattr(sys, "_MEIPASS", os.path.abspath(os.path.dirname(__file__)))
    return os.path.join(base_path, relative_path)


def default_url(settings: QSettings, profile: str) -> str:
    key = f"urls/{profile}"
    if settings.contains(key):
        return settings_value(settings, key, DEFAULT_URLS[profile])
    config_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    ini = QSettings(os.path.join(config_dir, "client.ini"), QSettings.Format.IniFormat)
    return str(ini.value(key, DEFAULT_URLS[profile])).strip()


def app_icon() -> QIcon:
    # Use the Windows-ready icon asset for the app and its taskbar/window icon.
    return QIcon(resource_path(os.path.join("assets", "tt_bills_logo.ico")))


def logo_pixmap(size: int = 64) -> QPixmap:
    renderer = QSvgRenderer(resource_path(os.path.join("assets", "tt_bills_logo.svg")))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    return QPixmap.fromImage(image)


def is_newer_version(candidate: str, current: str) -> bool:
    def parts(value):
        value = value.strip().lstrip("vV")
        try:
            return tuple(int(part) for part in value.split("."))
        except ValueError:
            return ()
    return bool(parts(candidate) and parts(current) and parts(candidate) > parts(current))


class ApiError(RuntimeError):
    def __init__(self, message: str, *, connection_state: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.connection_state = connection_state
        self.status_code = status_code


class ApiClient:
    def __init__(self, base_url: str, token: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        if token:
            self.session.headers.update({"Authorization": f"Bearer {token}"})

    def request(self, method: str, path: str, **kwargs):
        try:
            response = self.session.request(method, f"{self.base_url}{path}", timeout=kwargs.pop("timeout", 30), **kwargs)
        except requests.RequestException as error:
            raise ApiError(f"Could not reach the TT Bills service: {error}", connection_state="Disconnected") from error
        if not response.ok:
            try:
                detail = response.json().get("detail", response.text)
            except (ValueError, AttributeError):
                detail = response.text
            connection_state = {
                401: "Authentication failed",
                403: "Access denied",
                503: "Service unavailable",
            }.get(response.status_code)
            raise ApiError(f"Service returned {response.status_code}: {detail}",
                           connection_state=connection_state, status_code=response.status_code)
        return response

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs).json()

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs).json()

    def put(self, path, **kwargs):
        return self.request("PUT", path, **kwargs).json()

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs).json()


def settings_value(settings: QSettings, key: str, default: str) -> str:
    return str(settings.value(key, default))


class DashboardChartWidget(QWidget):
    def __init__(self, title: str, points: list[dict], chart_type: str, parent=None):
        super().__init__(parent)
        self.title = title
        self.points = points
        self.chart_type = chart_type
        self.setMinimumHeight(230)
        self.setMinimumWidth(440)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("white"))
        painter.setPen(QColor("#12304b"))
        painter.drawText(18, 26, self.title)
        if not self.points:
            painter.setPen(QColor("#657789"))
            painter.drawText(18, 62, "No values for this year")
            return
        left, right, top, bottom = 48, self.width() - 18, 48, self.height() - 42
        if right <= left or bottom <= top:
            return
        max_value = max(float(point["value"]) for point in self.points)
        max_value = max(max_value, 1.0)
        painter.setPen(QPen(QColor("#dce4eb"), 1))
        painter.drawLine(left, top, left, bottom)
        painter.drawLine(left, bottom, right, bottom)
        count = len(self.points)
        step = (right - left) / count
        painter.setFont(painter.font())
        if self.chart_type == "line":
            painter.setPen(QPen(QColor("#087b78"), 3))
            previous = None
            for index, point in enumerate(self.points):
                x = int(left + step * (index + 0.5))
                y = int(bottom - float(point["value"]) / max_value * (bottom - top))
                if previous:
                    painter.drawLine(previous[0], previous[1], x, y)
                painter.setBrush(QColor("#087b78"))
                painter.drawEllipse(x - 4, y - 4, 8, 8)
                previous = (x, y)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#16a39a"))
            width = max(5, min(38, int(step * 0.58)))
            for index, point in enumerate(self.points):
                x = int(left + step * (index + 0.5) - width / 2)
                height = int(float(point["value"]) / max_value * (bottom - top))
                painter.drawRoundedRect(x, bottom - height, width, height, 4, 4)
        painter.setPen(QColor("#657789"))
        for index, point in enumerate(self.points):
            x = int(left + step * (index + 0.5))
            label = str(point["label"])
            if len(label) > 16:
                label = label[:13] + "…"
            painter.drawText(x - 40, bottom + 18, 80, 18, Qt.AlignmentFlag.AlignHCenter, label)
        painter.end()


class AppAccountDialog(QDialog):
    def __init__(self, api: ApiClient, account: dict | None = None, parent=None):
        super().__init__(parent)
        self.api = api
        self.account = account
        self.roles = api.get("/api/v1/admin/roles")
        self.permission_catalog = api.get("/api/v1/admin/permissions")
        self.setWindowTitle("Edit app account" if account else "Add app account")
        self.resize(720, 760)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("These accounts sign in to TT Bills. They are separate from billed staff records."))
        form = QFormLayout()
        self.username = QLineEdit(account["username"] if account else "")
        self.username.setReadOnly(bool(account))
        self.display_name = QLineEdit((account or {}).get("display_name") or "")
        self.active = QCheckBox("Account enabled")
        self.active.setChecked((account or {}).get("active", True))
        form.addRow("Username", self.username)
        form.addRow("Display name", self.display_name)
        form.addRow("Status", self.active)
        layout.addLayout(form)
        layout.addWidget(QLabel("Roles"))
        self.role_checks = {}
        role_box = QWidget()
        role_layout = QVBoxLayout(role_box)
        current_roles = set((account or {}).get("roles", []))
        for role in self.roles:
            check = QCheckBox(f"{role['name']} — {role['description']}")
            check.setChecked(role["name"] in current_roles)
            self.role_checks[role["name"]] = check
            role_layout.addWidget(check)
        role_layout.addStretch(1)
        role_scroll = QScrollArea()
        role_scroll.setWidgetResizable(True)
        role_scroll.setMaximumHeight(150)
        role_scroll.setWidget(role_box)
        layout.addWidget(role_scroll)
        layout.addWidget(QLabel("Individual permission overrides: Inherit, Allow, or Deny"))
        self.override_checks = {}
        override_box = QWidget()
        override_layout = QVBoxLayout(override_box)
        overrides = (account or {}).get("permission_overrides", {})
        for item in self.permission_catalog:
            check = QCheckBox(f"{item['code']} — {item['description']}")
            check.setTristate(True)
            check.setCheckState({"allow": Qt.CheckState.Checked,
                                 "deny": Qt.CheckState.Unchecked}.get(overrides.get(item["code"]), Qt.CheckState.PartiallyChecked))
            self.override_checks[item["code"]] = check
            override_layout.addWidget(check)
        override_layout.addStretch(1)
        permission_scroll = QScrollArea()
        permission_scroll.setWidgetResizable(True)
        permission_scroll.setWidget(override_box)
        layout.addWidget(permission_scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self):
        role_names = [name for name, check in self.role_checks.items() if check.isChecked()]
        if not role_names:
            QMessageBox.warning(self, "Role required", "Assign at least one role to this account.")
            return
        overrides = {}
        for code, check in self.override_checks.items():
            state = check.checkState()
            if state == Qt.CheckState.Checked:
                overrides[code] = "allow"
            elif state == Qt.CheckState.Unchecked:
                overrides[code] = "deny"
        try:
            if self.account:
                self.api.put(f"/api/v1/admin/accounts/{self.account['id']}", json={
                    "display_name": self.display_name.text().strip(), "active": self.active.isChecked(),
                    "role_names": role_names, "permission_overrides": overrides,
                })
            else:
                result = self.api.post("/api/v1/admin/accounts", json={
                    "username": self.username.text().strip(), "display_name": self.display_name.text().strip(),
                    "role_names": role_names,
                })
                QMessageBox.information(
                    self, "Account created",
                    f"Account {result['username']} is ready. Share this one-time setup code securely; it expires in 72 hours:\n\n{result['setup_code']}"
                )
        except ApiError as error:
            QMessageBox.warning(self, "Account could not be saved", str(error))
            return
        self.accept()


class RoleDialog(QDialog):
    def __init__(self, api: ApiClient, role: dict | None = None, parent=None):
        super().__init__(parent)
        self.api = api
        self.role = role
        self.catalog = api.get("/api/v1/admin/permissions")
        self.setWindowTitle("Create role" if not role else f"Edit role · {role['name']}")
        self.resize(620, 680)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit((role or {}).get("name", ""))
        self.name.setEnabled(not role)
        self.description = QLineEdit((role or {}).get("description", ""))
        form.addRow("Role name", self.name)
        form.addRow("Description", self.description)
        layout.addLayout(form)
        permission_box = QWidget()
        permission_layout = QVBoxLayout(permission_box)
        assigned = set((role or {}).get("permissions", []))
        self.permissions = {}
        for item in self.catalog:
            check = QCheckBox(f"{item['code']} — {item['description']}")
            check.setChecked(item["code"] in assigned)
            self.permissions[item["code"]] = check
            permission_layout.addWidget(check)
        permission_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(permission_box)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self):
        permissions = [code for code, check in self.permissions.items() if check.isChecked()]
        try:
            if self.role:
                self.api.put(f"/api/v1/admin/roles/{self.role['name']}", json={
                    "description": self.description.text().strip(), "permissions": permissions,
                })
            else:
                self.api.post("/api/v1/admin/roles", json={
                    "name": self.name.text().strip(), "description": self.description.text().strip(),
                    "permissions": permissions,
                })
        except ApiError as error:
            QMessageBox.warning(self, "Role could not be saved", str(error))
            return
        self.accept()


class MailSettingsDialog(QDialog):
    def __init__(self, api: ApiClient, parent=None):
        super().__init__(parent)
        self.api = api
        self.setWindowTitle("Gmail mailbox")
        self.setMinimumWidth(570)
        self.settings = api.get("/api/v1/admin/mail-settings")
        layout = QVBoxLayout(self)
        intro = QLabel("Use a Gmail App Password, not your regular account password. The app password is encrypted before it is saved in Neon. Leave it blank to keep the saved value.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.sender = QLineEdit(self.settings.get("sender", ""))
        self.smtp_host = QLineEdit(self.settings.get("smtp_host", "smtp.gmail.com"))
        self.smtp_port = QLineEdit(str(self.settings.get("smtp_port", 587)))
        self.smtp_username = QLineEdit(self.settings.get("smtp_username", ""))
        self.smtp_password = QLineEdit()
        self.smtp_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.smtp_password.setPlaceholderText("Saved; leave blank to keep" if self.settings.get("has_smtp_password") else "Required for SMTP")
        self.test_recipient = QLineEdit()
        self.test_recipient.setPlaceholderText("Your email address")
        for label, widget in [
            ("Gmail address (sender)", self.sender), ("SMTP host", self.smtp_host),
            ("SMTP port", self.smtp_port), ("SMTP username", self.smtp_username),
            ("SMTP password / app password", self.smtp_password), ("Test recipient", self.test_recipient),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        status = "Configured" if self.settings.get("configured") else "Not configured yet"
        layout.addWidget(QLabel(f"Current status: {status}"))
        buttons = QHBoxLayout()
        save = QPushButton("Save mailbox settings")
        save.clicked.connect(self._save)
        test = QPushButton("Save and send test")
        test.clicked.connect(self._test)
        cancel = QPushButton("Close")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(save)
        buttons.addWidget(test)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _payload(self):
        try:
            smtp_port = int(self.smtp_port.text().strip())
        except ValueError as error:
            raise ApiError("Enter a valid SMTP port number.") from error
        return {
            "provider": "smtp", "sender": self.sender.text().strip(),
            "smtp_host": self.smtp_host.text().strip(), "smtp_port": smtp_port,
            "smtp_username": self.smtp_username.text().strip(), "smtp_password": self.smtp_password.text(),
        }

    def _save(self):
        try:
            result = self.api.put("/api/v1/admin/mail-settings", json=self._payload())
        except ApiError as error:
            QMessageBox.warning(self, "Mailbox settings could not be saved", str(error))
            return False
        self.settings.update(result)
        QMessageBox.information(self, "Gmail settings saved", "The Gmail settings were encrypted and saved in Neon Production.")
        return True

    def _test(self):
        recipient = self.test_recipient.text().strip()
        if not recipient:
            QMessageBox.information(self, "Test recipient required", "Enter the email address that should receive the test message.")
            return
        if QMessageBox.question(self, "Send test email", f"Send a test message to {recipient} using this mailbox?") != QMessageBox.StandardButton.Yes:
            return
        if not self._save():
            return
        try:
            self.api.post("/api/v1/admin/mail-settings/test", json={"recipient": recipient}, timeout=90)
        except ApiError as error:
            QMessageBox.warning(self, "Test email failed", str(error))
            return
        QMessageBox.information(self, "Test email sent", f"The test message was sent to {recipient}.")


class SettingsDialog(QDialog):
    def __init__(self, settings: QSettings, profile: str, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.profile = profile
        self.setWindowTitle("Local service address")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.api_url = QLineEdit(default_url(settings, "Production"))
        form.addRow("Local API URL", self.api_url)
        layout.addLayout(form)
        note = QLabel("The API runs on this computer and connects to the Neon Production database.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self):
        api_url = self.api_url.text().strip()
        if not valid_production_url(api_url):
            QMessageBox.warning(self, "Invalid API URL", "Use HTTPS, or HTTP with localhost/127.0.0.1 for the local API.")
            return
        self.settings.setValue("urls/Production", api_url)
        self.accept()


class AccountSetupDialog(QDialog):
    def __init__(self, base_url: str, parent=None):
        super().__init__(parent)
        self.base_url = base_url
        self.setWindowTitle("Create your password")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        note = QLabel(
            "Enter your one-time setup code and create a password with at least 12 characters. "
            "The setup code is issued by the service administrator."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.username = QLineEdit(DEFAULT_ADMIN_USERNAME)
        self.setup_key = QLineEdit()
        self.setup_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm = QLineEdit()
        self.confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Username", self.username)
        form.addRow("One-time setup code", self.setup_key)
        form.addRow("New password", self.password)
        form.addRow("Confirm password", self.confirm)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self):
        if self.password.text() != self.confirm.text():
            QMessageBox.warning(self, "Passwords do not match", "Enter the same password in both fields.")
            return
        if len(self.password.text()) < 12:
            QMessageBox.warning(self, "Password too short", "Use a password with at least 12 characters.")
            return
        try:
            ApiClient(self.base_url).post("/api/v1/auth/setup-password", json={
                "username": self.username.text().strip(),
                "setup_key": self.setup_key.text(),
                "password": self.password.text(),
            })
        except ApiError as error:
            QMessageBox.warning(self, "Password setup failed", str(error))
            return
        QMessageBox.information(self, "Password created", "Your password is set. Sign in to continue.")
        self.accept()


class LoginDialog(QDialog):
    def __init__(self, settings: QSettings, initial_profile: str | None = None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.api = None
        self.user = None
        self.profile = "Production"
        self.setWindowTitle("Sign in · TT Bills")
        self.setWindowIcon(app_icon())
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(14)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(logo_pixmap(64))
        title = QLabel("Welcome to TT Bills")
        title.setStyleSheet("font-size: 20pt; font-weight: 700; color: #12304b;")
        brand.addWidget(logo)
        brand.addWidget(title)
        brand.addStretch(1)
        subtitle = QLabel("Sign in to your billing workspace")
        subtitle.setObjectName("muted")
        layout.addLayout(brand)
        layout.addWidget(subtitle)
        form = QFormLayout()
        self.api_url = QLineEdit(default_url(settings, self.profile))
        self.username = QLineEdit(settings_value(settings, "last_username", DEFAULT_ADMIN_USERNAME))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Your account password")
        form.addRow("Service address", self.api_url)
        form.addRow("Username", self.username)
        form.addRow("Password", self.password)
        layout.addLayout(form)
        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        note = QLabel("Your password is not saved on this laptop. The app keeps your session only while it is open.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        actions = QHBoxLayout()
        setup = QPushButton("First-time password setup")
        setup.clicked.connect(self._setup_password)
        actions.addWidget(setup)
        actions.addStretch(1)
        self.login_button = QPushButton("Sign in")
        self.login_button.clicked.connect(self._login)
        actions.addWidget(self.login_button)
        layout.addLayout(actions)
        self.password.returnPressed.connect(self._login)

    def _valid_url(self):
        base_url = self.api_url.text().strip()
        if not valid_production_url(base_url):
            QMessageBox.warning(self, "Invalid service address", "Use HTTPS, or HTTP with localhost/127.0.0.1 for the local API.")
            return None
        return base_url.rstrip("/")

    def _setup_password(self):
        base_url = self._valid_url()
        if not base_url:
            return
        dialog = AccountSetupDialog(base_url, self)
        dialog.username.setText(self.username.text().strip() or DEFAULT_ADMIN_USERNAME)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.password.clear()
            self.password.setFocus()

    def _login(self):
        base_url = self._valid_url()
        if not base_url:
            return
        username = self.username.text().strip()
        password = self.password.text()
        if not username or not password:
            QMessageBox.information(self, "Sign in", "Enter your username and password.")
            return
        self.login_button.setEnabled(False)
        self.status_label.setText("Connecting to the service…")
        QApplication.processEvents()
        try:
            anonymous = ApiClient(base_url)
            result = anonymous.post("/api/v1/auth/login", json={"username": username, "password": password})
            token = result["access_token"]
            client = ApiClient(base_url, token)
            profile = client.get("/api/v1/auth/me")
            self.api = client
            self.user = profile
            self.settings.setValue(f"urls/{self.profile}", base_url)
            self.settings.setValue("profile", self.profile)
            self.settings.setValue("last_username", username)
            self.accept()
        except ApiError as error:
            self.status_label.setText(str(error))
            if error.status_code == 428:
                QMessageBox.information(self, "First-time setup", "Create a password using the one-time setup code, then sign in.")
        finally:
            self.login_button.setEnabled(True)


class EditRecordDialog(QDialog):
    def __init__(self, title: str, values: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(600)
        form = QFormLayout(self)
        form.setContentsMargins(24, 22, 24, 22)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)
        self.fields = {}
        name_parts = str(values.get("name") or "").split(maxsplit=1)
        rows = [
            ("per_number", "Per Number", values.get("per_number")),
            ("first_name", "First name", values.get("first_name") or (name_parts[0] if name_parts else "")),
            ("last_name", "Last name", values.get("last_name") or (name_parts[1] if len(name_parts) > 1 else "")),
            ("email", "Email", values.get("email")),
        ]
        for key, label, value in rows:
            edit = QLineEdit(str(value or ""))
            if key == "per_number" and value:
                edit.setReadOnly(True)
            form.addRow(label, edit)
            self.fields[key] = edit

        self.fields["pdf_name_override"] = QLineEdit(str(values.get("pdf_name_override") or ""))
        self.fields["pdf_name_override"].setPlaceholderText("Name only; month and .pdf are added automatically")
        form.addRow("Extracted PDF name", self.fields["pdf_name_override"])
        pdf_name_note = QLabel(
            "Example: 202611 - your name.pdf. Leave blank to use the default first-name or manager-title format."
        )
        pdf_name_note.setWordWrap(True)
        pdf_name_note.setObjectName("muted")
        form.addRow("Filename preview", pdf_name_note)

        self.fields["phone"] = QLineEdit(str(values.get("phone") or ""))
        self.fields["phone"].setPlaceholderText("+216 XX XXX XXX · leave blank until issued")
        if values.get("phone"):
            self.fields["phone"].setReadOnly(True)
            self.fields["phone"].setToolTip("Use the number assignment action to replace a saved line safely.")
        form.addRow("Professional phone number", self.fields["phone"])

        self.fields["plan"] = QLineEdit(str(values.get("plan") or ""))
        self.fields["plan"].setPlaceholderText("Plan or package name")
        form.addRow("Plan type", self.fields["plan"])

        self.fields["internet_allocated_gb"] = QDoubleSpinBox()
        self.fields["internet_allocated_gb"].setRange(0, 100000)
        self.fields["internet_allocated_gb"].setDecimals(3)
        self.fields["internet_allocated_gb"].setSuffix(" GB")
        self.fields["internet_allocated_gb"].setValue(float(values.get("internet_allocated_gb") or 0))
        form.addRow("Go internet allocated", self.fields["internet_allocated_gb"])

        self.fields["call_minutes_allocated"] = QDoubleSpinBox()
        self.fields["call_minutes_allocated"].setRange(0, 1000000)
        self.fields["call_minutes_allocated"].setDecimals(2)
        self.fields["call_minutes_allocated"].setSuffix(" min")
        self.fields["call_minutes_allocated"].setValue(float(values.get("call_minutes_allocated") or 0))
        form.addRow("Call minutes allocated", self.fields["call_minutes_allocated"])

        self.fields["active"] = QCheckBox("Active")
        self.fields["active"].setChecked(bool(values.get("active", True)))
        self.fields["is_manager"] = QCheckBox("Manager")
        self.fields["is_manager"].setChecked(bool(values.get("is_manager")))
        status_row = QHBoxLayout()
        status_row.setSpacing(20)
        status_row.addWidget(self.fields["active"])
        status_row.addWidget(self.fields["is_manager"])
        status_row.addStretch(1)
        form.addRow("Status", status_row)

        self.fields["manager_title"] = QComboBox()
        self.fields["manager_title"].addItem("Select title", None)
        self.fields["manager_title"].addItem("MR.", "MR.")
        self.fields["manager_title"].addItem("Mme.", "Mme.")
        title_index = self.fields["manager_title"].findData(values.get("manager_title"))
        if title_index >= 0:
            self.fields["manager_title"].setCurrentIndex(title_index)
        self.fields["manager_title"].setEnabled(bool(values.get("is_manager")))
        self.fields["is_manager"].toggled.connect(self.fields["manager_title"].setEnabled)
        form.addRow("Manager title", self.fields["manager_title"])

        start_month = values.get("employment_start_month")
        start_year = values.get("employment_start_year")
        if not start_month or not start_year:
            active_from = str(values.get("active_from") or "")
            try:
                parsed_start = QDate.fromString(active_from[:10], "yyyy-MM-dd")
                if parsed_start.isValid():
                    start_month, start_year = parsed_start.month(), parsed_start.year()
            except (TypeError, ValueError):
                pass
        start_month = int(start_month or QDate.currentDate().month())
        start_year = int(start_year or QDate.currentDate().year())
        self.fields["employment_start_month"] = QComboBox()
        for number, month_name in enumerate((
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        ), start=1):
            self.fields["employment_start_month"].addItem(month_name, number)
        self.fields["employment_start_month"].setCurrentIndex(start_month - 1)
        form.addRow("Employment start month", self.fields["employment_start_month"])

        self.fields["employment_start_year"] = QSpinBox()
        self.fields["employment_start_year"].setRange(1950, QDate.currentDate().year() + 1)
        self.fields["employment_start_year"].setValue(start_year)
        form.addRow("Employment start year", self.fields["employment_start_year"])

        added_at = values.get("directory_added_at")
        added_text = str(added_at)[:10] if added_at else "Set automatically when saved"
        added_note = QLabel(f"Added to directory: {added_text} · tenure starts from this date, not line assignment.")
        added_note.setWordWrap(True)
        added_note.setObjectName("muted")
        form.addRow("Directory record", added_note)

        self.fields["inactive_from"] = QLineEdit(str(values.get("inactive_from") or ""))
        self.fields["inactive_from"].setPlaceholderText("YYYY-MM-DD · auto-filled when deactivated; editable")
        form.addRow("Last active date", self.fields["inactive_from"])
        self.fields["active"].toggled.connect(self._active_changed)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def payload(self):
        out = {}
        for key, widget in self.fields.items():
            if isinstance(widget, QCheckBox):
                out[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                out[key] = widget.currentData()
            elif isinstance(widget, QDoubleSpinBox):
                out[key] = widget.value()
            elif isinstance(widget, QSpinBox):
                out[key] = widget.value()
            else:
                value = widget.text().strip()
                out[key] = value or None
        if not out.get("phone"):
            out["plan"] = None
            out["internet_allocated_gb"] = None
            out["call_minutes_allocated"] = None
        return out

    def _active_changed(self, active):
        if active:
            self.fields["inactive_from"].clear()
        elif not self.fields["inactive_from"].text().strip():
            self.fields["inactive_from"].setText(date.today().isoformat())


class AssignPhoneDialog(QDialog):
    def __init__(self, staff_records: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Assign professional number")
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        form.setContentsMargins(24, 22, 24, 22)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)
        note = QLabel(
            "Enter the number issued by the bank, then select the registered user it belongs to."
        )
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        self.phone = QLineEdit()
        self.phone.setPlaceholderText("+216 XX XXX XXX")
        form.addRow("Professional number", self.phone)
        self.user_box = QComboBox()
        self.user_box.addItem("Select a registered user", None)
        for staff in staff_records:
            fallback_first, fallback_last = MainWindow._split_name(staff.get("name"))
            first_name = staff.get("first_name") or fallback_first
            last_name = staff.get("last_name") or fallback_last
            full_name = f"{first_name} {last_name}".strip()
            self.user_box.addItem(f"{full_name} · {staff['per_number']}", staff["per_number"])
        form.addRow("User", self.user_box)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class DeletePhoneDialog(QDialog):
    def __init__(self, line_records: list[dict], staff_records: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Delete professional number")
        self.setMinimumWidth(480)
        form = QFormLayout(self)
        form.setContentsMargins(24, 22, 24, 22)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)
        note = QLabel(
            "Choose the number to remove. Processed numbers are protected so their history stays available."
        )
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        self.phone_box = QComboBox()
        staff_by_number = {staff["per_number"]: staff for staff in staff_records}
        for line in line_records:
            staff = staff_by_number.get(line.get("per_number"))
            if staff:
                fallback_first, fallback_last = MainWindow._split_name(staff.get("name"))
                name = f"{staff.get('first_name') or fallback_first} {staff.get('last_name') or fallback_last}".strip()
            else:
                name = "Unassigned"
            label = f"{format_tunisian_phone(line['phone'])} · {name}"
            try:
                if normalize_tunisian_phone(line["phone"]) != str(line["phone"]):
                    label += f" [saved as {line['phone']}]"
            except ValueError:
                label += f" [saved as {line['phone']}]"
            self.phone_box.addItem(label, line["phone"])
        form.addRow("Number", self.phone_box)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Delete number")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class MainWindow(QMainWindow):
    def __init__(self, profile: str, api: ApiClient, user: dict):
        super().__init__()
        self.settings = QSettings("RDGN", APP_NAME)
        self.profile = profile
        self.api = api
        self.user = user
        self.permissions = set(user.get("permissions", []))
        self.current_pdf = None
        self.current_pdf_page = 0
        self.current_bill = None
        self.setWindowTitle("TT Bills | RDGN Tunis")
        self.setWindowIcon(app_icon())
        self.resize(1320, 850)
        self._build_ui()
        self._activate_session()

    def _build_ui(self):
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(26, 22, 26, 24)
        outer.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(14)
        title_box = QVBoxLayout()
        title = QLabel("TT Bills")
        title.setObjectName("title")
        subtitle = QLabel("RDGN Tunis · Internal billing workspace")
        subtitle.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.env_badge = QLabel()
        self.env_badge.setObjectName("environment")
        header.addWidget(self.env_badge)
        self.connection_badge = QLabel("● Not configured")
        self.connection_badge.setObjectName("connectionStatus")
        self.connection_badge.setToolTip("Connection status for the selected environment")
        header.addWidget(self.connection_badge)
        check_connection = QPushButton("Check connection")
        check_connection.clicked.connect(lambda: self._activate_session(show_error=True))
        header.addWidget(check_connection)
        self.account_badge = QLabel(self.user.get("display_name") or self.user.get("username", ""))
        self.account_badge.setObjectName("environment")
        header.addWidget(self.account_badge)
        sign_out = QPushButton("Sign out")
        sign_out.clicked.connect(self._switch_account)
        header.addWidget(sign_out)
        settings_btn = QPushButton("Connection settings")
        settings_btn.clicked.connect(self._open_settings)
        header.addWidget(settings_btn)
        outer.addLayout(header)
        self.status = QLabel("Configure a service connection to get started.")
        self.status.setObjectName("status")
        outer.addWidget(self.status)
        self.update_banner = QFrame()
        self.update_banner.setObjectName("card")
        update_layout = QHBoxLayout(self.update_banner)
        update_layout.setContentsMargins(14, 10, 14, 10)
        self.update_text = QLabel("")
        update_layout.addWidget(self.update_text, 1)
        self.update_button = QPushButton("Download update")
        self.update_button.clicked.connect(self.download_update)
        update_layout.addWidget(self.update_button)
        self.update_banner.hide()
        outer.addWidget(self.update_banner)

        self.tabs = QTabWidget()
        self.dashboard_page = self._build_dashboard()
        self.directory_page = self._build_directory()
        self.process_page = self._build_process()
        self.bills_page = self._build_bills()
        self.replies_page = self._build_replies()
        self.reminders_page = self._build_reminders()
        self.admin_page = self._build_admin()
        tabs = [
            (self.dashboard_page, "Dashboard", "dashboard.view"),
            (self.directory_page, "Users", "directory.view"),
            (self.process_page, "Process invoices", "invoices.process"),
            (self.bills_page, "Bills & email", "bills.view"),
            (self.replies_page, "Replies & deductions", "declarations.manage"),
            (self.reminders_page, "Reminders", "reminders.view"),
        ]
        for widget, label, permission in tabs:
            index = self.tabs.addTab(widget, label)
            self.tabs.setTabVisible(index, permission in self.permissions)
        admin_index = self.tabs.addTab(self.admin_page, "Administration")
        self.tabs.setTabVisible(admin_index, bool(self.permissions & {"accounts.manage", "roles.manage", "mail.settings.manage"}))
        self.tabs.currentChanged.connect(self._refresh_current)
        outer.addWidget(self.tabs, 1)
        self.setCentralWidget(root)
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #f5f7fa; color: #192b3e; font-family: 'Segoe UI'; font-size: 10pt; }
            QFrame#card { background: white; border: 1px solid #e2e8ef; border-radius: 10px; }
            QLabel#title { font-size: 22pt; font-weight: 700; color: #12304b; }
            QLabel#muted { color: #657789; }
            QLabel#environment { background: #e6f3f1; color: #12625e; padding: 6px 12px; border-radius: 12px; font-weight: 700; }
            QLabel#connectionStatus { background: #edf1f5; color: #506478; padding: 7px 12px; border-radius: 12px; font-weight: 700; }
            QLabel#status { color: #506478; padding: 5px 2px; }
            QTabWidget::pane { border: 1px solid #e2e8ef; background: #f5f7fa; border-radius: 8px; }
            QTabBar::tab { background: #e9eef3; padding: 12px 18px; margin-right: 5px; border-top-left-radius: 7px; border-top-right-radius: 7px; }
            QTabBar::tab:selected { background: white; color: #087b78; font-weight: 700; }
            QPushButton { background: #087b78; color: white; border: 0; min-width: 116px; max-width: 340px; min-height: 36px; padding: 8px 16px; border-radius: 6px; font-weight: 600; }
            QPushButton:hover { background: #066562; }
            QPushButton:disabled { background: #a8bbb9; }
            QLineEdit, QComboBox, QDateEdit, QDoubleSpinBox, QSpinBox, QTextEdit { background: white; border: 1px solid #cdd7e1; border-radius: 5px; padding: 8px; }
            QTableWidget { background: white; border: 1px solid #e2e8ef; gridline-color: #edf1f5; selection-background-color: #d7efec; selection-color: #15384d; }
            QTableWidget::item { padding: 7px 9px; }
            QHeaderView::section { background: #edf2f6; border: 0; border-bottom: 1px solid #dce4eb; padding: 10px 12px; font-weight: 700; }
            QSplitter::handle { background: #e2e8ef; height: 6px; }
        """)

    @staticmethod
    def _page_layout(page):
        layout = QVBoxLayout(page)
        layout.setContentsMargins(26, 22, 26, 24)
        layout.setSpacing(18)
        return layout

    @staticmethod
    def _table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        return table

    def _build_dashboard(self):
        content = QWidget()
        layout = self._page_layout(content)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(QLabel("Reporting year"))
        self.year_box = QComboBox()
        self.year_box.currentTextChanged.connect(lambda _: self._safe(self.refresh_dashboard))
        top.addWidget(self.year_box)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._safe(self.refresh_dashboard))
        top.addWidget(refresh)
        top.addStretch(1)
        layout.addLayout(top)
        self.dashboard_cards = []
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 4)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        for i in range(6):
            card = QFrame()
            card.setObjectName("card")
            box = QVBoxLayout(card)
            box.setContentsMargins(20, 17, 20, 17)
            box.setSpacing(8)
            name = QLabel("—")
            name.setObjectName("muted")
            value = QLabel("—")
            value.setStyleSheet("font-size: 19pt; font-weight: 700; color: #12304b;")
            box.addWidget(name)
            box.addWidget(value)
            grid.addWidget(card, i // 3, i % 3)
            self.dashboard_cards.append((name, value))
        for pair, label in zip(self.dashboard_cards, ["Median bill amount", "Amount to deduct", "Private voice declared", "Response rate", "Median data usage", "Processed line-months"]):
            pair[0].setText(label)
        layout.addLayout(grid)
        self.user_stats = self._table(["Per Number", "User", "Months", "Median bill (DT)", "Min bill (DT)",
                                       "Max bill (DT)", "Deduct total (DT)", "Min deduct (DT)", "Max deduct (DT)",
                                       "Private (DT)", "Median data", "Min data", "Max data", "Reply rate"])
        layout.addWidget(QLabel("Annual user summary"))
        layout.addWidget(self.user_stats)
        graph_frame = QFrame()
        graph_frame.setObjectName("card")
        graph_layout = QVBoxLayout(graph_frame)
        graph_layout.setContentsMargins(18, 16, 18, 16)
        graph_layout.setSpacing(12)
        graph_heading = QLabel("Dashboard graphs")
        graph_heading.setStyleSheet("font-size: 14pt; font-weight: 700; color: #12304b;")
        graph_layout.addWidget(graph_heading)
        builder = QGridLayout()
        self.chart_title = QLineEdit()
        self.chart_title.setPlaceholderText("Name this graph")
        self.chart_metric = QComboBox()
        self.chart_metric.addItem("Billed amount (DT)", "billed")
        self.chart_metric.addItem("Automatic deductions (DT)", "deductions")
        self.chart_metric.addItem("Private declared (DT)", "private_declared")
        self.chart_metric.addItem("Data usage", "data_usage")
        self.chart_metric.addItem("Response rate (%)", "response_rate")
        self.chart_group = QComboBox()
        self.chart_group.addItem("By month", "month")
        self.chart_group.addItem("By user", "user")
        self.chart_aggregation = QComboBox()
        self.chart_aggregation.addItem("Total", "total")
        self.chart_aggregation.addItem("Median", "median")
        self.chart_aggregation.addItem("Average", "average")
        self.chart_type = QComboBox()
        self.chart_type.addItem("Bar", "bar")
        self.chart_type.addItem("Line", "line")
        self.chart_user = QComboBox()
        self.chart_user.addItem("All users", "")
        builder.addWidget(QLabel("Title"), 0, 0)
        builder.addWidget(self.chart_title, 1, 0)
        builder.addWidget(QLabel("Measure"), 0, 1)
        builder.addWidget(self.chart_metric, 1, 1)
        builder.addWidget(QLabel("Group"), 0, 2)
        builder.addWidget(self.chart_group, 1, 2)
        builder.addWidget(QLabel("Combine values"), 0, 3)
        builder.addWidget(self.chart_aggregation, 1, 3)
        builder.addWidget(QLabel("Chart type"), 0, 4)
        builder.addWidget(self.chart_type, 1, 4)
        builder.addWidget(QLabel("Selected user"), 0, 5)
        builder.addWidget(self.chart_user, 1, 5)
        create_graph = QPushButton("Create graph")
        create_graph.clicked.connect(lambda: self._safe(self.create_dashboard_chart))
        builder.addWidget(create_graph, 1, 6)
        graph_layout.addLayout(builder)
        self.chart_metric.currentIndexChanged.connect(self._chart_metric_changed)
        self.chart_host = QWidget()
        self.chart_list_layout = QVBoxLayout(self.chart_host)
        self.chart_list_layout.setContentsMargins(0, 0, 0, 0)
        self.chart_list_layout.setSpacing(10)
        graph_scroll = QScrollArea()
        graph_scroll.setWidgetResizable(True)
        graph_scroll.setMinimumHeight(250)
        graph_scroll.setMaximumHeight(380)
        graph_scroll.setWidget(self.chart_host)
        graph_layout.addWidget(graph_scroll)
        self.chart_frame = graph_frame
        self.chart_frame.setVisible("dashboard.charts.manage" in self.permissions)
        layout.addWidget(graph_frame)
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setWidget(content)
        return page

    def _chart_metric_changed(self, _index):
        if self.chart_metric.currentData() == "response_rate":
            self.chart_aggregation.setCurrentIndex(self.chart_aggregation.findData("average"))
            self.chart_aggregation.setEnabled(False)
        else:
            self.chart_aggregation.setEnabled(True)

    def create_dashboard_chart(self):
        title = self.chart_title.text().strip()
        if not title:
            raise ApiError("Enter a title for the graph.")
        payload = {
            "title": title,
            "metric": self.chart_metric.currentData(),
            "group_by": self.chart_group.currentData(),
            "aggregation": self.chart_aggregation.currentData(),
            "chart_type": self.chart_type.currentData(),
            "per_number": self.chart_user.currentData() or None,
        }
        self.api.post("/api/v1/dashboard-charts", json=payload)
        self.chart_title.clear()
        self.refresh_saved_charts()

    def refresh_saved_charts(self):
        if "dashboard.charts.manage" not in self.permissions or not self.year_box.currentText():
            return
        while self.chart_list_layout.count():
            item = self.chart_list_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        configs = self.api.get("/api/v1/dashboard-charts")
        year = int(self.year_box.currentText())
        for config in configs:
            result = self.api.get(f"/api/v1/dashboard-charts/{config['id']}/data", params={"year": year})
            card = QFrame()
            card.setObjectName("card")
            row = QHBoxLayout(card)
            chart = DashboardChartWidget(config["title"], result["points"], config["chart_type"])
            row.addWidget(chart, 1)
            remove = QPushButton("Delete")
            remove.clicked.connect(lambda _checked=False, chart_id=config["id"]: self.delete_dashboard_chart(chart_id))
            row.addWidget(remove)
            self.chart_list_layout.addWidget(card)
        self.chart_list_layout.addStretch(1)

    def delete_dashboard_chart(self, chart_id):
        self.api.delete(f"/api/v1/dashboard-charts/{chart_id}")
        self.refresh_saved_charts()

    def _build_directory(self):
        page = QWidget()
        layout = self._page_layout(page)
        heading = QHBoxLayout()
        heading.setSpacing(12)
        title = QLabel("Staff directory")
        title.setStyleSheet("font-size: 15pt; font-weight: 700; color: #12304b;")
        hint = QLabel("Add users here. Assign a professional number after it has been issued.")
        hint.setObjectName("muted")
        heading.addWidget(title)
        heading.addWidget(hint)
        heading.addStretch(1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._safe(self.refresh_directory))
        heading.addWidget(refresh)
        add_user = QPushButton("Add user")
        add_user.clicked.connect(lambda: self._safe(lambda: self._edit_directory(None)))
        heading.addWidget(add_user)
        layout.addLayout(heading)

        self.staff_table = self._table(["Per Number", "Name", "Professional phone", "Plan / allowances",
                                        "Email", "Manager", "Status", "Employment start", "Added to directory",
                                        "Last active date"])
        layout.addWidget(self.staff_table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        edit_user = QPushButton("Edit selected user")
        edit_user.clicked.connect(lambda: self._safe(lambda: self._edit_directory(self.staff_table)))
        assign_number = QPushButton("Assign professional number")
        assign_number.clicked.connect(lambda: self._safe(self._assign_phone_number))
        delete_number = QPushButton("Delete mistaken number")
        delete_number.clicked.connect(lambda: self._safe(self._delete_phone_number))
        actions.addWidget(edit_user)
        actions.addWidget(assign_number)
        actions.addWidget(delete_number)
        actions.addStretch(1)
        layout.addLayout(actions)
        return page

    def _build_process(self):
        page = QWidget()
        layout = self._page_layout(page)
        intro = QLabel("Select the billing month and both Tunisie Telecom global invoice PDFs. The server validates totals before saving bills.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)
        self.process_month = QLineEdit(date.today().strftime("%Y-%m"))
        self.pdf_paths = [QLineEdit(), QLineEdit()]
        form.addRow("Billing month (YYYY-MM)", self.process_month)
        for i in range(2):
            row = QHBoxLayout()
            row.addWidget(self.pdf_paths[i], 1)
            button = QPushButton("Browse…")
            button.clicked.connect(lambda _, index=i: self._browse_pdf(index))
            row.addWidget(button)
            form.addRow(f"Invoice PDF {i+1}", row)
        layout.addLayout(form)
        run = QPushButton("Validate and process month")
        run.clicked.connect(lambda: self._safe(self.process_month_files))
        layout.addWidget(run)
        self.process_result = QTextEdit()
        self.process_result.setReadOnly(True)
        self.process_result.setPlaceholderText("Processing summary will appear here.")
        layout.addWidget(self.process_result, 1)
        return page

    def _build_bills(self):
        page = QWidget()
        layout = self._page_layout(page)
        controls = QHBoxLayout()
        controls.setSpacing(12)
        filters = QHBoxLayout()
        filters.setSpacing(10)
        filters.addWidget(QLabel("Billing month"))
        self.bills_month = QComboBox()
        self.bills_month.currentTextChanged.connect(lambda _: self._safe(self.refresh_bills))
        filters.addWidget(self.bills_month)
        self.bill_format = QComboBox()
        self.bill_format.addItem("Standard bill", "standard")
        self.bill_format.addItem("Highlighted breakdown", "highlighted")
        self.bill_format.currentIndexChanged.connect(lambda: self._safe(self.preview_selected_bill))
        filters.addWidget(self.bill_format)
        controls.addLayout(filters)
        controls.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._safe(self.refresh_bills))
        actions.addWidget(refresh)
        download = QPushButton("Download selected PDF(s)")
        download.clicked.connect(lambda: self._safe(self.download_selected_pdfs))
        actions.addWidget(download)
        download_all = QPushButton("Download month ZIP")
        download_all.setToolTip("Download all bills for this month in the selected PDF format.")
        download_all.clicked.connect(lambda: self._safe(self.download_month_pdfs_zip))
        actions.addWidget(download_all)
        send = QPushButton("Send selected bill(s)")
        send.clicked.connect(lambda: self._safe(self.send_selected_bills))
        actions.addWidget(send)
        transmission = QPushButton("Record transmission date")
        transmission.clicked.connect(lambda: self._safe(self.record_transmission))
        actions.addWidget(transmission)
        controls.addLayout(actions)
        layout.addLayout(controls)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.bills_table = self._table(["Phone", "User", "Email", "Billed (DT)", "Deduct (DT)", "Sent", "Reply"])
        self.bills_table.itemSelectionChanged.connect(lambda: self._safe(self.preview_selected_bill))
        splitter.addWidget(self.bills_table)
        preview_panel = QWidget()
        preview_layout = QHBoxLayout(preview_panel)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(14)
        self.pdf_page_label = QLabel("Choose a bill to preview")
        self.pdf_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pdf_page_label.setMinimumSize(400, 420)
        self.pdf_page_label.setStyleSheet("background: #e8edf2; border-radius: 7px;")
        scroll = QScrollArea()
        scroll.setWidget(self.pdf_page_label)
        scroll.setWidgetResizable(True)
        preview_layout.addWidget(scroll, 2)
        side = QVBoxLayout()
        self.email_preview = QTextEdit()
        self.email_preview.setReadOnly(True)
        self.email_preview.setPlaceholderText("Email message preview")
        side.addWidget(QLabel("Message preview"))
        side.addWidget(self.email_preview, 1)
        page_nav = QHBoxLayout()
        self.page_label = QLabel("Page —")
        previous = QPushButton("Previous")
        following = QPushButton("Next")
        previous.clicked.connect(lambda: self._change_pdf_page(-1))
        following.clicked.connect(lambda: self._change_pdf_page(1))
        page_nav.addWidget(previous)
        page_nav.addWidget(self.page_label)
        page_nav.addWidget(following)
        side.addLayout(page_nav)
        side_widget = QWidget()
        side_widget.setLayout(side)
        preview_layout.addWidget(side_widget, 1)
        splitter.addWidget(preview_panel)
        splitter.setSizes([340, 440])
        layout.addWidget(splitter, 1)
        return page

    def _build_replies(self):
        page = QWidget()
        layout = self._page_layout(page)
        controls = QHBoxLayout()
        controls.setSpacing(12)
        controls.addWidget(QLabel("Billing month"))
        self.reply_month = QComboBox()
        self.reply_month.currentTextChanged.connect(lambda _: self._safe(self.refresh_replies))
        controls.addWidget(self.reply_month)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._safe(self.refresh_replies))
        controls.addWidget(refresh)
        controls.addStretch(1)
        export = QPushButton("Export deductions workbook")
        export.clicked.connect(lambda: self._safe(self.export_deductions))
        controls.addWidget(export)
        layout.addLayout(controls)
        self.reply_table = self._table(["Phone", "User", "Billed (DT)", "Auto deduction (DT)", "Private declared (DT)", "Reply date", "Warning"])
        self.reply_table.itemSelectionChanged.connect(self._select_reply)
        layout.addWidget(self.reply_table, 1)
        editor = QFrame()
        editor.setObjectName("card")
        form = QHBoxLayout(editor)
        form.setContentsMargins(18, 16, 18, 16)
        form.setSpacing(14)
        self.reply_date = QLineEdit()
        self.reply_date.setPlaceholderText("YYYY-MM-DD")
        self.reply_amount = QDoubleSpinBox()
        self.reply_amount.setRange(0, 1000000)
        self.reply_amount.setDecimals(3)
        self.reply_amount.setSpecialValueText("Not entered")
        self.reply_note = QLineEdit()
        self.reply_note.setPlaceholderText("Optional note")
        save = QPushButton("Save reply")
        save.clicked.connect(lambda: self._safe(self.save_reply))
        for label, widget in [("Reply date", self.reply_date), ("Private voice (DT)", self.reply_amount), ("Note", self.reply_note)]:
            box = QVBoxLayout()
            box.addWidget(QLabel(label))
            box.addWidget(widget)
            form.addLayout(box, 1)
        form.addWidget(save)
        layout.addWidget(editor)
        return page

    def _build_reminders(self):
        page = QWidget()
        layout = self._page_layout(page)
        bar = QHBoxLayout()
        bar.setSpacing(12)
        refresh = QPushButton("Refresh due reminders")
        refresh.clicked.connect(lambda: self._safe(self.refresh_reminders))
        send = QPushButton("Send due reminders")
        send.clicked.connect(lambda: self._safe(self.send_reminders))
        bar.addWidget(refresh)
        bar.addStretch(1)
        bar.addWidget(send)
        layout.addLayout(bar)
        self.reminder_table = self._table(["Phone", "User", "Email", "Month", "Transmitted", "Last attempt", "Status"])
        layout.addWidget(self.reminder_table, 1)
        self.reminder_note = QLabel("Reminders become due 14 days after the recorded transmission date. Failed attempts can be retried after 24 hours.")
        self.reminder_note.setWordWrap(True)
        self.reminder_note.setObjectName("muted")
        layout.addWidget(self.reminder_note)
        return page

    def _build_admin(self):
        page = QWidget()
        layout = self._page_layout(page)
        header = QHBoxLayout()
        title = QLabel("App accounts")
        title.setStyleSheet("font-size: 15pt; font-weight: 700; color: #12304b;")
        header.addWidget(title)
        header.addStretch(1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._safe(self.refresh_admin))
        header.addWidget(refresh)
        layout.addLayout(header)
        self.account_table = self._table(["Username", "Display name", "Roles", "Status", "Password", "Last sign-in"])
        layout.addWidget(self.account_table, 1)
        actions = QHBoxLayout()
        self.add_account_button = QPushButton("Add account")
        self.add_account_button.clicked.connect(lambda: self._safe(self.add_app_account))
        self.edit_account_button = QPushButton("Edit selected")
        self.edit_account_button.clicked.connect(lambda: self._safe(self.edit_app_account))
        self.setup_code_button = QPushButton("Issue password setup code")
        self.setup_code_button.clicked.connect(lambda: self._safe(self.issue_account_setup_code))
        self.roles_button = QPushButton("Manage roles")
        self.roles_button.clicked.connect(lambda: self._safe(self.manage_roles))
        self.mail_settings_button = QPushButton("Gmail sending settings")
        self.mail_settings_button.clicked.connect(lambda: self._safe(self.open_mail_settings))
        for button in [self.add_account_button, self.edit_account_button, self.setup_code_button,
                       self.roles_button, self.mail_settings_button]:
            actions.addWidget(button)
        layout.addLayout(actions)
        return page

    def refresh_admin(self):
        if "accounts.manage" in self.permissions:
            accounts = self.api.get("/api/v1/admin/accounts")
            self.account_records = accounts
            self.account_table.setRowCount(len(accounts))
            for index, account in enumerate(accounts):
                values = [account["username"], account.get("display_name"), ", ".join(account["roles"]),
                          "Enabled" if account["active"] else "Disabled",
                          "Set" if account["password_configured"] else "Needs setup", account.get("last_login_at")]
                self._fill_row(self.account_table, index, values)
        else:
            self.account_table.setRowCount(0)
        self.add_account_button.setVisible("accounts.manage" in self.permissions)
        self.edit_account_button.setVisible("accounts.manage" in self.permissions)
        self.setup_code_button.setVisible("accounts.manage" in self.permissions)
        self.roles_button.setVisible("roles.manage" in self.permissions)
        self.mail_settings_button.setVisible("mail.settings.manage" in self.permissions)

    def _selected_app_account(self):
        selected = self.account_table.selectionModel().selectedRows()
        if len(selected) != 1:
            QMessageBox.information(self, "Select an account", "Select one app account first.")
            return None
        username = self.account_table.item(selected[0].row(), 0).text()
        return next((row for row in self.account_records if row["username"] == username), None)

    def add_app_account(self):
        dialog = AppAccountDialog(self.api, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh_admin()

    def edit_app_account(self):
        account = self._selected_app_account()
        if not account:
            return
        dialog = AppAccountDialog(self.api, account, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh_admin()

    def issue_account_setup_code(self):
        account = self._selected_app_account()
        if not account:
            return
        result = self.api.post(f"/api/v1/admin/accounts/{account['id']}/setup-code")
        QMessageBox.information(
            self, "One-time setup code",
            f"Share this code securely with {result['username']}. It expires in 72 hours:\n\n{result['setup_code']}"
        )
        self.refresh_admin()

    def manage_roles(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Manage app roles")
        dialog.resize(660, 520)
        layout = QVBoxLayout(dialog)
        table = self._table(["Role", "Description", "Permission count"])
        layout.addWidget(table, 1)
        def refresh_roles():
            roles = self.api.get("/api/v1/admin/roles")
            table.setRowCount(len(roles))
            for index, role in enumerate(roles):
                self._fill_row(table, index, [role["name"], role["description"], len(role["permissions"])])
            return roles
        roles = refresh_roles()
        buttons = QHBoxLayout()
        create = QPushButton("Create role")
        edit = QPushButton("Edit selected")
        delete = QPushButton("Delete selected")
        close = QPushButton("Close")
        buttons.addWidget(create)
        buttons.addWidget(edit)
        buttons.addWidget(delete)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        def selected_role():
            selected = table.selectionModel().selectedRows()
            if len(selected) != 1:
                QMessageBox.information(dialog, "Select a role", "Select one role first.")
                return None
            name = table.item(selected[0].row(), 0).text()
            return next((role for role in roles if role["name"] == name), None)
        def create_role():
            nonlocal roles
            editor = RoleDialog(self.api, parent=dialog)
            if editor.exec() == QDialog.DialogCode.Accepted:
                roles = refresh_roles()
        def edit_role():
            nonlocal roles
            role = selected_role()
            if not role:
                return
            if role["name"] in {"developer", "supervisor", "backup"}:
                QMessageBox.information(dialog, "Built-in role", "Built-in roles are protected. Create a custom role to change access.")
                return
            editor = RoleDialog(self.api, role, dialog)
            if editor.exec() == QDialog.DialogCode.Accepted:
                roles = refresh_roles()
        def delete_role():
            nonlocal roles
            role = selected_role()
            if not role:
                return
            if QMessageBox.question(dialog, "Delete role", f"Delete the custom role '{role['name']}'?") != QMessageBox.StandardButton.Yes:
                return
            self.api.delete(f"/api/v1/admin/roles/{role['name']}")
            roles = refresh_roles()
        create.clicked.connect(create_role)
        edit.clicked.connect(edit_role)
        delete.clicked.connect(delete_role)
        close.clicked.connect(dialog.accept)
        dialog.exec()

    def open_mail_settings(self):
        dialog = MailSettingsDialog(self.api, self)
        dialog.exec()

    def _set_connection_status(self, state, detail=""):
        colors = {
            "Connected": ("#e4f3eb", "#17633d"),
            "Checking…": ("#fff2d9", "#80540a"),
            "Not configured": ("#edf1f5", "#506478"),
            "Disconnected": ("#fde9e7", "#9b2c22"),
            "Authentication failed": ("#fde9e7", "#9b2c22"),
            "Access denied": ("#fde9e7", "#9b2c22"),
            "Service unavailable": ("#fde9e7", "#9b2c22"),
        }
        background, foreground = colors.get(state, colors["Disconnected"])
        self.connection_badge.setText(f"● {state}")
        self.connection_badge.setStyleSheet(
            f"background: {background}; color: {foreground}; padding: 7px 12px; border-radius: 12px; font-weight: 700;"
        )
        self.connection_badge.setToolTip(detail or f"{self.profile} connection: {state}")

    def check_for_updates(self):
        try:
            response = requests.get(
                f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest",
                headers={"Accept": "application/vnd.github+json"}, timeout=(2, 4),
            )
            if response.status_code == 404:
                return
            response.raise_for_status()
            release = response.json()
            tag = str(release.get("tag_name", ""))
            if not is_newer_version(tag, APP_VERSION):
                return
            asset = next((item for item in release.get("assets", [])
                          if item.get("name") == "TT-Bills-Setup.exe"), None)
            checksums = next((item for item in release.get("assets", [])
                              if item.get("name") == "SHA256SUMS"), None)
            if (not asset or not checksums
                    or not asset.get("browser_download_url", "").startswith("https://github.com/")
                    or not checksums.get("browser_download_url", "").startswith("https://github.com/")):
                return
            self.update_tag = tag
            self.update_download_url = asset["browser_download_url"]
            self.update_checksums_url = checksums["browser_download_url"]
            self.update_text.setText(f"TT Bills {tag} is available. You are using {APP_VERSION}.")
            self.update_banner.show()
        except (requests.RequestException, ValueError, TypeError):
            # Update checks are optional and must not block access to the internal service.
            return

    def download_update(self):
        if not getattr(self, "update_download_url", None):
            return
        if QMessageBox.question(
            self, "Install update", f"Download and open TT Bills {self.update_tag} installer?"
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            response = requests.get(self.update_download_url, stream=True, timeout=(5, 60))
            response.raise_for_status()
            target = os.path.join(tempfile.gettempdir(), f"TT-Bills-Setup-{self.update_tag}.exe")
            digest = hashlib.sha256()
            with open(target, "wb") as installer:
                for chunk in response.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        installer.write(chunk)
                        digest.update(chunk)
            checksums_response = requests.get(self.update_checksums_url, timeout=(5, 20))
            checksums_response.raise_for_status()
            expected = next((line.split()[0] for line in checksums_response.text.splitlines()
                             if line.split()[-1].lstrip("*") == "TT-Bills-Setup.exe"), None)
            if not expected or not hmac.compare_digest(digest.hexdigest().lower(), expected.lower()):
                os.remove(target)
                raise ApiError("The downloaded installer did not match the release SHA-256 checksum.")
            subprocess.Popen([target], close_fds=True)
            self.close()
        except (requests.RequestException, OSError, ApiError) as error:
            QMessageBox.warning(self, "Update download failed", str(error))

    def _activate_session(self, show_error=True):
        self._set_connection_status("Checking…", f"Checking the {self.profile} API and database…")
        self.env_badge.setText(self.profile.upper())
        self.env_badge.setStyleSheet("background: #fff0d8; color: #86520d; padding: 6px 12px; border-radius: 12px; font-weight: 700;" if self.profile == "Production" else "")
        try:
            current = self.api.get("/api/v1/auth/me", timeout=5)
            if current.get("id") != self.user.get("id"):
                raise ApiError("The signed-in account changed. Sign out and sign in again.")
            self.permissions = set(current.get("permissions", []))
            self.user = current
            self.account_badge.setText(current.get("display_name") or current.get("username", ""))
            self.api.get("/api/v1/years", timeout=5)
        except ApiError as error:
            state = error.connection_state or "Disconnected"
            self._set_connection_status(state, str(error))
            self.status.setText(f"{self.profile} connection failed: {error}")
            if show_error:
                QMessageBox.warning(self, "Connection check failed", str(error))
            if error.status_code == 401:
                self._switch_account()
            return
        self._set_connection_status("Connected", f"{self.profile} API and database are responding at {self.api.base_url}")
        self.status.setText(f"Connected to {self.profile} service at {self.api.base_url}")
        self.refresh_all()

    def _clear_data(self):
        for table_name in ("user_stats", "staff_table", "bills_table", "reply_table", "reminder_table"):
            table = getattr(self, table_name, None)
            if table is not None:
                table.setRowCount(0)
        for combo_name in ("year_box", "bills_month", "reply_month"):
            combo = getattr(self, combo_name, None)
            if combo is not None:
                combo.blockSignals(True)
                combo.clear()
                combo.blockSignals(False)
        for name in ("staff_records", "line_records", "bill_records", "reply_records", "reminder_records"):
            setattr(self, name, [])
        for _, value in getattr(self, "dashboard_cards", []):
            value.setText("—")
        if getattr(self, "current_pdf", None):
            self.current_pdf.close()
        self.current_pdf = None
        self.current_bill = None
        if hasattr(self, "pdf_page_label"):
            self.pdf_page_label.setText("Choose a bill to preview")
            self.pdf_page_label.setPixmap(QPixmap())
            self.page_label.setText("Page —")
            self.email_preview.clear()
        if hasattr(self, "process_result"):
            self.process_result.clear()
        for field in getattr(self, "pdf_paths", []):
            field.clear()
        if hasattr(self, "reply_date"):
            self.reply_date.clear()
            self.reply_amount.setValue(0)
            self.reply_note.clear()

    def _open_settings(self):
        dialog = SettingsDialog(self.settings, self.profile, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            QMessageBox.information(self, "Service address saved", "Sign in again to connect to the updated service address.")
            self._switch_account()

    def _switch_account(self):
        try:
            self.api.post("/api/v1/auth/logout", timeout=5)
        except ApiError:
            pass
        dialog = LoginDialog(self.settings, self.profile, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.close()
            return
        self.profile = dialog.profile
        self.api = dialog.api
        self.user = dialog.user
        self.permissions = set(self.user.get("permissions", []))
        self._clear_data()
        for index in range(self.tabs.count()):
            label_permission = {
                "Dashboard": "dashboard.view", "Users": "directory.view",
                "Process invoices": "invoices.process", "Bills & email": "bills.view",
                "Replies & deductions": "declarations.manage", "Reminders": "reminders.view",
            }.get(self.tabs.tabText(index))
            self.tabs.setTabVisible(index, bool(label_permission and label_permission in self.permissions))
        self.tabs.setTabVisible(6, bool(self.permissions & {"accounts.manage", "roles.manage", "mail.settings.manage"}))
        self.chart_frame.setVisible("dashboard.charts.manage" in self.permissions)
        self.refresh_admin()
        self.account_badge.setText(self.user.get("display_name") or self.user.get("username", ""))
        self._activate_session(show_error=True)

    def _safe(self, operation):
        if not self.api:
            QMessageBox.information(self, "Sign in", "Sign in to the TT Bills service before continuing.")
            return
        try:
            operation()
        except ApiError as error:
            if error.connection_state:
                self._set_connection_status(error.connection_state, str(error))
            self.status.setText(str(error))
            QMessageBox.warning(self, "Service request failed", str(error))
        except Exception as error:
            self.status.setText(str(error))
            QMessageBox.critical(self, "Action failed", str(error))

    def refresh_all(self):
        actions = []
        if "dashboard.view" in self.permissions:
            actions.extend([self.refresh_years, self.refresh_dashboard])
        if "bills.view" in self.permissions:
            actions.append(self.refresh_month_lists)
        if "directory.view" in self.permissions:
            actions.append(self.refresh_directory)
        if self.permissions & {"accounts.manage", "roles.manage", "mail.settings.manage"}:
            actions.append(self.refresh_admin)
        self._safe(lambda: [action() for action in actions])

    def _refresh_current(self, index):
        actions = [self.refresh_dashboard, self.refresh_directory, lambda: None, self.refresh_bills,
                   self.refresh_replies, self.refresh_reminders, self.refresh_admin]
        if self.api and index < len(actions):
            self._safe(actions[index])

    def refresh_years(self):
        years = self.api.get("/api/v1/years")
        current = self.year_box.currentText()
        self.year_box.blockSignals(True)
        self.year_box.clear()
        self.year_box.addItems([str(year) for year in years])
        if current in [str(year) for year in years]:
            self.year_box.setCurrentText(current)
        self.year_box.blockSignals(False)

    def refresh_month_lists(self):
        months = self.api.get("/api/v1/months")
        for combo in (self.bills_month, self.reply_month):
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(months)
            if current in months:
                combo.setCurrentText(current)
            combo.blockSignals(False)

    def refresh_dashboard(self):
        if not self.api:
            return
        if not self.year_box.count():
            self.refresh_years()
        year = self.year_box.currentText()
        if not year:
            for _, value in self.dashboard_cards:
                value.setText("—")
            self.user_stats.setRowCount(0)
            return
        data = self.api.get(f"/api/v1/dashboard/{year}")
        values = [f"{data['median_billed']:,.3f} DT", f"{data['total_to_deduct']:,.3f} DT",
                  f"{data['private_declared']:,.3f} DT", f"{data['response_rate']:.1f}%",
                  "—" if data["median_data_usage"] is None else f"{data['median_data_usage']:,.3f}", str(data["processed_line_months"])]
        for (_, value), text in zip(self.dashboard_cards, values):
            value.setText(text)
        rows = data["users"]
        self.user_stats.setRowCount(len(rows))
        for r, item in enumerate(rows):
            values = [item["per_number"], item["staff_name"], item["months_billed"], f"{item['median_monthly_bill']:,.3f}",
                      f"{item['min_monthly_bill']:,.3f}", f"{item['max_monthly_bill']:,.3f}",
                      f"{item['deduction_total']:,.3f}", f"{item['min_monthly_deduction']:,.3f}",
                      f"{item['max_monthly_deduction']:,.3f}", f"{item['private_declared']:,.3f}",
                      item["median_data_usage"], item["min_data_usage"], item["max_data_usage"],
                      f"{item['response_rate']:.1f}%"]
            self._fill_row(self.user_stats, r, values)
        current_user_filter = self.chart_user.currentData()
        self.chart_user.blockSignals(True)
        self.chart_user.clear()
        self.chart_user.addItem("All users", "")
        for item in rows:
            if item.get("per_number"):
                self.chart_user.addItem(f"{item['staff_name']} · {item['per_number']}", item["per_number"])
        if current_user_filter:
            index = self.chart_user.findData(current_user_filter)
            if index >= 0:
                self.chart_user.setCurrentIndex(index)
        self.chart_user.blockSignals(False)
        self.refresh_saved_charts()

    def refresh_directory(self):
        if not self.api:
            return
        data = self.api.get("/api/v1/directory")
        self.staff_records = data["staff"]
        self.line_records = data["lines"]
        line_by_user = {}
        for line in self.line_records:
            per_number = line.get("per_number")
            if per_number:
                line_by_user[per_number] = line
        self.staff_table.setRowCount(len(self.staff_records))
        for i, row in enumerate(self.staff_records):
            fallback_first, fallback_last = self._split_name(row.get("name"))
            first_name = row.get("first_name") or fallback_first
            last_name = row.get("last_name") or fallback_last
            line = line_by_user.get(row["per_number"], {})
            phone_text = format_tunisian_phone(line["phone"]) if line.get("phone") else ""
            plan = line.get("plan") or "—"
            data_quota = line.get("internet_allocated_gb")
            minute_quota = line.get("call_minutes_allocated")
            allowances = (
                f"{plan} · {float(data_quota or 0):g} GB · {float(minute_quota or 0):g} min"
                if line else "—"
            )
            start = ""
            if row.get("employment_start_month") and row.get("employment_start_year"):
                start = f"{int(row['employment_start_month']):02d}/{row['employment_start_year']}"
            elif row.get("active_from"):
                start = str(row["active_from"])[:7]
            values = [row["per_number"], f"{first_name} {last_name}".strip(), phone_text, allowances,
                      row["email"], "Yes" if row["is_manager"] else "No",
                      "Active" if row["active"] else "Inactive", start,
                      str(row.get("directory_added_at") or "")[:10], row["inactive_from"]]
            self._fill_row(self.staff_table, i, values)

    @staticmethod
    def _split_name(name):
        parts = str(name or "").strip().split(maxsplit=1)
        return (parts[0], parts[1] if len(parts) > 1 else "") if parts else ("", "")

    @staticmethod
    def _fill_row(table, row_index, values):
        for col, value in enumerate(values):
            table.setItem(row_index, col, QTableWidgetItem("" if value is None else str(value)))

    def _edit_directory(self, table):
        values = {}
        if table is not None:
            selected = table.selectionModel().selectedRows()
            if not selected:
                QMessageBox.information(self, "Select a row", "Select a record to edit.")
                return
            key = table.item(selected[0].row(), 0).text()
            values = next(row for row in self.staff_records if row["per_number"] == key)
            fallback_first, fallback_last = self._split_name(values.get("name"))
            first_name = values.get("first_name") or fallback_first
            last_name = values.get("last_name") or fallback_last
            assigned_line = next((line for line in self.line_records if line.get("per_number") == key), {})
            line_fields = {field: assigned_line.get(field) for field in (
                "phone", "plan", "internet_allocated_gb", "call_minutes_allocated"
            )}
            values = {**values, **line_fields, "first_name": first_name, "last_name": last_name}
        dialog = EditRecordDialog("Add user" if not values else "Edit user", values, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dialog.payload()
        key = payload.pop("per_number")
        first_name = (payload.pop("first_name") or "").strip()
        last_name = (payload.pop("last_name") or "").strip()
        if not key:
            QMessageBox.warning(self, "Missing identifier", "Enter a Per Number.")
            return
        if not first_name or not last_name:
            QMessageBox.warning(self, "Name required", "Enter both a first name and a last name.")
            return
        if not payload.get("phone") and (
            payload.get("plan") or payload.get("internet_allocated_gb") or payload.get("call_minutes_allocated")
        ):
            QMessageBox.warning(self, "Phone number required", "Enter a professional number before saving its plan and allowances.")
            return
        if payload.get("is_manager") and not payload.get("manager_title"):
            QMessageBox.warning(self, "Manager title required", "Select MR. or Mme. for this manager.")
            return
        if payload.get("phone"):
            try:
                payload["phone"] = normalize_tunisian_phone(payload["phone"])
            except ValueError as error:
                QMessageBox.warning(self, "Invalid phone number", str(error))
                return
        payload["name"] = f"{first_name} {last_name}"
        payload["first_name"] = first_name
        payload["last_name"] = last_name
        self.api.put("/api/v1/staff/" + quote(key, safe=""), json=payload)
        self.refresh_directory()
        self._select_staff(key)
        self.status.setText(f"User {first_name} {last_name} saved.")
        QMessageBox.information(self, "User saved", f"{first_name} {last_name} was saved and selected in the user list.")

    def _select_staff(self, per_number):
        for index, staff in enumerate(self.staff_records):
            if staff["per_number"] == per_number:
                self.staff_table.selectRow(index)
                item = self.staff_table.item(index, 0)
                if item is not None:
                    self.staff_table.scrollToItem(item)
                return

    def _assign_phone_number(self):
        if not self.staff_records:
            QMessageBox.information(self, "No users", "Add a user before assigning a professional number.")
            return
        dialog = AssignPhoneDialog(self.staff_records, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        raw_phone = dialog.phone.text().strip()
        try:
            phone = normalize_tunisian_phone(raw_phone)
        except ValueError as error:
            QMessageBox.warning(self, "Invalid phone number", str(error))
            return
        per_number = dialog.user_box.currentData()
        if not per_number:
            QMessageBox.warning(self, "User required", "Select the registered user this number belongs to.")
            return
        row = next(staff for staff in self.staff_records if staff["per_number"] == per_number)
        fallback_first, fallback_last = self._split_name(row.get("name"))
        first_name = row.get("first_name") or fallback_first
        last_name = row.get("last_name") or fallback_last
        full_name = f"{first_name} {last_name}".strip()
        matches = []
        for line in self.line_records:
            try:
                if normalize_tunisian_phone(line["phone"]) == phone:
                    matches.append(line)
            except ValueError:
                continue
        if len(matches) > 1:
            QMessageBox.warning(
                self, "Duplicate number",
                "Several saved entries resolve to this number. Delete the duplicate entries before assigning it.",
            )
            return
        existing = matches[0] if matches else None
        if existing and existing.get("per_number") != row["per_number"]:
            if QMessageBox.question(
                self, "Reassign number",
                f"{format_tunisian_phone(phone)} is currently assigned to another user. Reassign it to {full_name}?",
            ) != QMessageBox.StandardButton.Yes:
                return
        other_numbers = []
        for line in self.line_records:
            if line.get("per_number") != row["per_number"] or (existing and line["phone"] == existing["phone"]):
                continue
            try:
                other_phone = normalize_tunisian_phone(line["phone"])
            except ValueError:
                other_phone = str(line["phone"])
            if other_phone != phone:
                other_numbers.append(line["phone"])
        if other_numbers:
            numbers = ", ".join(format_tunisian_phone(number) for number in other_numbers)
            QMessageBox.warning(
                self, "User already has a number",
                f"{full_name} already has {numbers}. Delete the incorrect entry before assigning another number.",
            )
            return
        payload = {
            "plan": existing.get("plan") if existing else None,
            "per_number": row["per_number"],
            "display_name": full_name,
            "file_tag": (existing.get("file_tag") if existing else None) or "main",
            "file_label": (existing.get("file_label") if existing else None) or last_name.upper(),
            "active": bool(row["active"]),
            "active_from": (existing.get("active_from") if existing else None) or date.today().isoformat(),
            "inactive_from": (existing.get("inactive_from") if existing else None) or row.get("inactive_from"),
        }
        saved_phone = existing["phone"] if existing else phone
        self.api.put("/api/v1/lines/" + quote(saved_phone, safe=""), json=payload)
        self.refresh_directory()
        self._select_staff(row["per_number"])
        self.status.setText(f"Professional number {format_tunisian_phone(phone)} assigned to {full_name}.")
        QMessageBox.information(
            self, "Number assigned",
            f"{format_tunisian_phone(phone)} is now linked to {full_name} for invoice processing.",
        )

    def _delete_phone_number(self):
        if not self.line_records:
            QMessageBox.information(self, "No numbers", "There are no registered professional numbers to delete.")
            return
        dialog = DeletePhoneDialog(self.line_records, self.staff_records, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        phone = dialog.phone_box.currentData()
        if not phone:
            QMessageBox.warning(self, "Number required", "Select the number to delete.")
            return
        display_phone = format_tunisian_phone(phone)
        if QMessageBox.question(
            self, "Confirm number deletion",
            f"Remove {display_phone} from the registered number list? "
            "Processed bill history will be retained and will prevent deletion.",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.api.delete("/api/v1/lines/" + quote(phone, safe=""))
        self.refresh_directory()
        self.status.setText(f"Professional number {display_phone} deleted.")
        QMessageBox.information(self, "Number deleted", f"{display_phone} was removed from the registered number list.")

    def _browse_pdf(self, index):
        path, _ = QFileDialog.getOpenFileName(self, "Choose Tunisie Telecom invoice", "", "PDF files (*.pdf)")
        if path:
            self.pdf_paths[index].setText(path)

    def process_month_files(self):
        month = self.process_month.text().strip()
        paths = [field.text().strip() for field in self.pdf_paths]
        if not month or any(not path or not os.path.isfile(path) for path in paths):
            raise ApiError("Enter a billing month and choose both invoice PDFs.")
        with open(paths[0], "rb") as first, open(paths[1], "rb") as second:
            result = self.api.post("/api/v1/process-month", data={"month": month},
                                   files=[("files", (os.path.basename(paths[0]), first, "application/pdf")),
                                          ("files", (os.path.basename(paths[1]), second, "application/pdf"))], timeout=180)
        self.process_result.setPlainText("Month processed and reconciled.\n\n" + "\n".join(
            [f"Found active registered lines: {len(result['found'])}", f"Missing from invoice: {len(result['missing'])}",
             f"Unregistered lines: {len(result['unregistered'])}", "", "Invoices:"] +
            [f"• {x['file']} — {x['total_ht']:,.3f} DT ({x['invoice_no']})" for x in result["invoices"]]
        ))
        self.refresh_month_lists()
        self.bills_month.setCurrentText(month)
        self.reply_month.setCurrentText(month)
        bills_was_visible = self.tabs.currentWidget() is self.bills_page
        self.tabs.setCurrentWidget(self.bills_page)
        if bills_was_visible:
            self.refresh_bills()
        if self.bills_table.rowCount():
            self.bills_table.selectRow(0)

    def refresh_bills(self):
        if not self.api or not self.bills_month.currentText():
            return
        month = quote(self.bills_month.currentText(), safe="")
        rows = self.api.get(f"/api/v1/bills?month={month}")
        self.bill_records = rows
        self.bills_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = [format_tunisian_phone(row["phone"]), row["staff_name"] or row["display_name"], row["email"],
                      f"{float(row.get('G') or 0):,.3f}", f"{float(row.get('P') or 0):,.3f}", row["sent_at"], row["replied_at"]]
            self._fill_row(self.bills_table, i, values)
        if self.current_pdf:
            self.current_pdf.close()
        self.current_pdf = None
        self.pdf_page_label.setText("Choose a bill to preview")
        self.pdf_page_label.setPixmap(QPixmap())
        self.page_label.setText("Page —")
        self.email_preview.clear()

    def _selected_bill_rows(self):
        selected = sorted({index.row() for index in self.bills_table.selectionModel().selectedRows()})
        return [self.bill_records[index] for index in selected]

    def preview_selected_bill(self):
        rows = self._selected_bill_rows()
        if not rows:
            return
        row = rows[0]
        self.current_bill = row
        fmt = self.bill_format.currentData()
        if self.current_pdf:
            self.current_pdf.close()
        pdf = self.api.request("GET", f"/api/v1/bills/{row['id']}/pdf", params={"format": fmt}).content
        self.current_pdf = fitz.open(stream=pdf, filetype="pdf")
        self.current_pdf_page = 0
        self.email_preview.setPlainText(row.get("email_preview") or "")
        self._render_pdf_page()

    def download_selected_pdfs(self):
        rows = self._selected_bill_rows()
        if not rows:
            QMessageBox.information(self, "Select bills", "Select one or more bills to download.")
            return
        output_dir = QFileDialog.getExistingDirectory(self, "Choose a folder for the bill PDFs")
        if not output_dir:
            return
        month = self.bills_month.currentText()
        fmt = self.bill_format.currentData()
        variant = "breakdown" if fmt == "highlighted" else "bill"
        saved, failed = [], []
        for row in rows:
            try:
                phone = normalize_tunisian_phone(row["phone"])
                label = str(row.get("staff_name") or row.get("display_name") or "user")
                safe_label = "".join(
                    char if char.isalnum() or char in "-_" else "_" for char in label
                ).strip("_-")[:48] or "user"
                file_name = f"{month.replace('-', '')}_{safe_label}_{phone}_{variant}.pdf"
                path = os.path.join(output_dir, file_name)
                stem, extension = os.path.splitext(path)
                copy_number = 2
                while os.path.exists(path):
                    path = f"{stem}_{copy_number}{extension}"
                    copy_number += 1
                response = self.api.request(
                    "GET", f"/api/v1/bills/{row['id']}/pdf", params={"format": fmt}
                )
                if not response.content.startswith(b"%PDF"):
                    raise ApiError("The service did not return a valid PDF.")
                with open(path, "wb") as output:
                    output.write(response.content)
                saved.append(path)
            except (ApiError, OSError, ValueError) as error:
                display_phone = format_tunisian_phone(row.get("phone"))
                failed.append(f"{display_phone}: {error}")
        message = f"Saved {len(saved)} PDF(s) to:\n{output_dir}"
        if failed:
            message += f"\n\nFailed: {len(failed)}\n" + "\n".join(failed)
        if failed and not saved:
            QMessageBox.warning(self, "PDF download failed", message)
        else:
            QMessageBox.information(self, "Bill PDFs downloaded", message)

    def download_month_pdfs_zip(self):
        month = self.bills_month.currentText().strip()
        if not month:
            QMessageBox.information(self, "Select a month", "Choose a billing month before downloading its PDF archive.")
            return
        fmt = self.bill_format.currentData()
        suggested_name = f"{month}_bills_{fmt}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save all month PDFs as a ZIP", suggested_name, "ZIP archives (*.zip)"
        )
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            response = self.api.request(
                "GET", "/api/v1/bills/archive", params={"month": month, "format": fmt}, timeout=300
            )
            if not response.content.startswith(b"PK"):
                raise ApiError("The service did not return a valid ZIP archive.")
            with open(path, "wb") as archive:
                archive.write(response.content)
        except (ApiError, OSError) as error:
            QMessageBox.warning(self, "PDF archive download failed", str(error))
            return
        QMessageBox.information(
            self, "PDF archive downloaded", f"Saved all {month} PDFs in {fmt} format to:\n{path}"
        )

    def _render_pdf_page(self):
        if not self.current_pdf:
            return
        page = self.current_pdf[self.current_pdf_page]
        pix = page.get_pixmap(matrix=fitz.Matrix(1.25, 1.25), alpha=False)
        image = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
        self.pdf_page_label.setPixmap(QPixmap.fromImage(image).scaled(700, 700, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.page_label.setText(f"Page {self.current_pdf_page + 1} of {len(self.current_pdf)}")

    def _change_pdf_page(self, step):
        if self.current_pdf:
            self.current_pdf_page = max(0, min(len(self.current_pdf) - 1, self.current_pdf_page + step))
            self._render_pdf_page()

    def send_selected_bills(self):
        rows = self._selected_bill_rows()
        if not rows:
            QMessageBox.information(self, "Select bills", "Select one or more bills to send.")
            return
        fmt = self.bill_format.currentData()
        names = "\n".join(f"{row['staff_name'] or row['display_name']} — {row['email']}" for row in rows)
        if QMessageBox.question(self, "Confirm email", f"Send {len(rows)} bill(s) using the configured Gmail account and {fmt} format?\n\n{names}") != QMessageBox.StandardButton.Yes:
            return
        sent = 0
        failed = []
        for row in rows:
            try:
                self.api.post(f"/api/v1/bills/{row['id']}/send", json={"format": fmt}, timeout=90)
                sent += 1
            except ApiError as error:
                failed.append(f"{format_tunisian_phone(row['phone'])}: {error}")
        message = f"Sent: {sent}\nFailed: {len(failed)}"
        if failed:
            message += "\n\n" + "\n".join(failed)
        QMessageBox.information(self, "Bill email results", message)
        self.refresh_bills()

    def record_transmission(self):
        rows = self._selected_bill_rows()
        if len(rows) != 1:
            QMessageBox.information(self, "Select one bill", "Select exactly one bill to record its transmission date.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Record transmission")
        form = QFormLayout(dialog)
        sent_at = QDateEdit()
        sent_at.setCalendarPopup(True)
        sent_at.setDate(QDate.currentDate())
        form.addRow("Transmission date", sent_at)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.api.post(f"/api/v1/bills/{rows[0]['id']}/transmission", json={"sent_at": sent_at.date().toString("yyyy-MM-dd")})
            self.refresh_bills()

    def refresh_replies(self):
        if not self.api or not self.reply_month.currentText():
            return
        rows = self.api.get(f"/api/v1/bills?month={quote(self.reply_month.currentText(), safe='')}")
        self.reply_records = rows
        self.reply_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = [format_tunisian_phone(row["phone"]), row["staff_name"] or row["display_name"], f"{float(row.get('G') or 0):,.3f}",
                      f"{float(row.get('P') or 0):,.3f}", row.get("declared_voice"), row.get("replied_at"), row.get("warning")]
            self._fill_row(self.reply_table, i, values)

    def _select_reply(self):
        selected = self.reply_table.selectionModel().selectedRows()
        if not selected:
            return
        row = self.reply_records[selected[0].row()]
        self.reply_date.setText(str(row.get("replied_at") or ""))
        self.reply_amount.setValue(float(row.get("declared_voice") or 0))
        self.reply_note.setText(row.get("note") or "")

    def save_reply(self):
        selected = self.reply_table.selectionModel().selectedRows()
        if len(selected) != 1:
            raise ApiError("Select exactly one bill to save a declaration.")
        row = self.reply_records[selected[0].row()]
        date_text = self.reply_date.text().strip()
        if date_text:
            try:
                if date.fromisoformat(date_text).isoformat() != date_text:
                    raise ValueError
            except ValueError as error:
                raise ApiError("Enter the reply date as YYYY-MM-DD.") from error
        amount = self.reply_amount.value()
        if amount > 0 and not date_text:
            raise ApiError("Enter the reply date before saving a private voice declaration.")
        payload = {"replied_at": date_text or None, "declared_voice": amount if amount > 0 else None, "note": self.reply_note.text().strip() or None}
        self.api.put(f"/api/v1/bills/{row['id']}/declaration", json=payload)
        self.refresh_replies()

    def export_deductions(self):
        month = self.reply_month.currentText()
        if not month:
            return
        target, _ = QFileDialog.getSaveFileName(self, "Save deductions workbook", f"Deductions_{month}.xlsx", "Excel workbook (*.xlsx)")
        if target:
            content = self.api.request("GET", f"/api/v1/deductions/{quote(month, safe='')}/export").content
            with open(target, "wb") as output:
                output.write(content)
            QMessageBox.information(self, "Workbook saved", target)

    def refresh_reminders(self):
        if not self.api:
            return
        rows = self.api.get("/api/v1/reminders")
        self.reminder_records = rows
        self.reminder_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            state = row.get("reminder_error") or "Due"
            values = [format_tunisian_phone(row.get("phone")), row.get("staff_name") or row.get("display_name"), row.get("email"), row.get("month"),
                      row.get("sent_at"), row.get("reminder_attempted_at"), state]
            self._fill_row(self.reminder_table, i, values)
        self.reminder_note.setText(f"{len(rows)} reminder(s) are due. Follow-ups become due 14 days after transmission; failed attempts can be retried after 24 hours.")

    def send_reminders(self):
        if QMessageBox.question(self, "Send reminders", "Send all currently due reminders using the configured Gmail account?") != QMessageBox.StandardButton.Yes:
            return
        result = self.api.post("/api/v1/reminders/send", timeout=300)
        QMessageBox.information(self, "Reminder results", f"Sent: {len(result['sent'])}\nFailed: {len(result['failed'])}")
        self.refresh_reminders()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("RDGN")
    app.setWindowIcon(app_icon())
    settings = QSettings("RDGN", APP_NAME)
    login = LoginDialog(settings)
    if login.exec() != QDialog.DialogCode.Accepted:
        return 0
    window = MainWindow(login.profile, login.api, login.user)
    window.show()
    QTimer.singleShot(1800, window.check_for_updates)
    window.update_timer = QTimer(window)
    window.update_timer.setInterval(10 * 60 * 1000)
    window.update_timer.timeout.connect(window.check_for_updates)
    window.update_timer.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
