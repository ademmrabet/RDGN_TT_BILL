"""PostgreSQL storage and query helpers for the TT billing workflow."""
import datetime as dt
import json
import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


SCHEMA = """
CREATE TABLE IF NOT EXISTS staff(
  per_number TEXT PRIMARY KEY, name TEXT NOT NULL, first_name TEXT, last_name TEXT, email TEXT,
  manager_title TEXT,
  is_manager INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
  active_from TEXT, inactive_from TEXT,
  directory_added_at DATE NOT NULL DEFAULT CURRENT_DATE,
  employment_start_month SMALLINT, employment_start_year SMALLINT,
  pdf_name_override TEXT
);
CREATE TABLE IF NOT EXISTS lines(
  phone TEXT PRIMARY KEY, plan TEXT, per_number TEXT REFERENCES staff(per_number),
  display_name TEXT, file_tag TEXT, file_label TEXT, active INTEGER NOT NULL DEFAULT 1,
  active_from TEXT, inactive_from TEXT,
  internet_allocated_gb NUMERIC(12,3), call_minutes_allocated NUMERIC(12,2)
);
CREATE TABLE IF NOT EXISTS invoices(
  id BIGSERIAL PRIMARY KEY, month TEXT, file_name TEXT, invoice_no TEXT UNIQUE,
  total_ht NUMERIC(14,3), sum_lines NUMERIC(14,3), warnings TEXT, uploaded_at TEXT
);
CREATE TABLE IF NOT EXISTS line_bills(
  id BIGSERIAL PRIMARY KEY, month TEXT, phone TEXT REFERENCES lines(phone),
  invoice_id BIGINT REFERENCES invoices(id), owner_per_number TEXT,
  "E" INTEGER, "F" INTEGER, "G" NUMERIC(14,3), "H" NUMERIC(18,3),
  "I" NUMERIC(14,3), "J" NUMERIC(14,3), "K" NUMERIC(14,3), "L" NUMERIC(14,3),
  "U" TEXT, "V" TEXT, "W" TEXT, abonnements NUMERIC(14,3), consommations NUMERIC(14,3),
  remises NUMERIC(14,3), sections TEXT, header_clips TEXT,
  pdf_path TEXT, pdf_alt_path TEXT, UNIQUE(month, phone)
);
CREATE TABLE IF NOT EXISTS declarations(
  line_bill_id BIGINT PRIMARY KEY REFERENCES line_bills(id),
  sent_at TEXT, replied_at TEXT, declared_voice NUMERIC(14,3), note TEXT,
  reminder_sent_at TEXT, reminder_attempted_at TEXT, reminder_error TEXT
);
CREATE TABLE IF NOT EXISTS deductions(
  line_bill_id BIGINT PRIMARY KEY REFERENCES line_bills(id),
  amount NUMERIC(14,3), rule TEXT, warning TEXT, is_manager INTEGER, computed_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log(
  id BIGSERIAL PRIMARY KEY, at TEXT, action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS app_users(
  id BIGSERIAL PRIMARY KEY, username TEXT NOT NULL UNIQUE, display_name TEXT,
  password_hash TEXT, active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
  last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS roles(
  id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS permissions(
  code TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS user_roles(
  user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
  PRIMARY KEY(user_id,role_id)
);
CREATE TABLE IF NOT EXISTS role_permissions(
  role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
  permission_code TEXT NOT NULL REFERENCES permissions(code) ON DELETE CASCADE,
  PRIMARY KEY(role_id,permission_code)
);
CREATE TABLE IF NOT EXISTS user_permission_overrides(
  user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  permission_code TEXT NOT NULL REFERENCES permissions(code) ON DELETE CASCADE,
  effect TEXT NOT NULL CHECK(effect IN ('allow','deny')),
  PRIMARY KEY(user_id,permission_code)
);
CREATE TABLE IF NOT EXISTS app_sessions(
  token_hash TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS password_setup_tokens(
  token_hash TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT
);
CREATE TABLE IF NOT EXISTS login_failures(
  username TEXT NOT NULL, attempted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_settings(
  setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dashboard_charts(
  id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
  title TEXT NOT NULL, metric TEXT NOT NULL, group_by TEXT NOT NULL, per_number TEXT,
  aggregation TEXT NOT NULL, chart_type TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_line_bills_month ON line_bills(month);
CREATE INDEX IF NOT EXISTS idx_declarations_sent ON declarations(sent_at, replied_at);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON app_sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_login_failures_user ON login_failures(username,attempted_at);
"""


class HybridRow(dict):
    """Mapping-style row that also supports the prototype's row[0] reads."""

    def __init__(self, values, columns):
        super().__init__(zip(columns, values))
        self._values = values

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class QueryResult:
    def __init__(self, cursor):
        self._cursor = cursor
        self.rowcount = cursor.rowcount
        self._columns = [item.name for item in cursor.description] if cursor.description else []
        if not self._columns:
            cursor.close()
            self._cursor = None

    def fetchone(self):
        if self._cursor is None:
            return None
        values = self._cursor.fetchone()
        self._cursor.close()
        self._cursor = None
        return HybridRow(values, self._columns) if values is not None else None

    def fetchall(self):
        if self._cursor is None:
            return []
        rows = self._cursor.fetchall()
        self._cursor.close()
        self._cursor = None
        return [HybridRow(values, self._columns) for values in rows]

    def __iter__(self):
        if self._cursor is None:
            return iter(())

        def rows():
            try:
                for values in self._cursor:
                    yield HybridRow(values, self._columns)
            finally:
                self._cursor.close()
                self._cursor = None

        return rows()


class PostgresConnection:
    """Small DB-API adapter preserving the app's existing execute/fetch calls."""

    def __init__(self, connection):
        self._connection = connection

    @property
    def closed(self):
        return bool(self._connection.closed)

    def execute(self, query, params=None):
        cursor = self._connection.cursor()
        cursor.execute(query.replace("?", "%s"), params or ())
        return QueryResult(cursor)

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type:
            self.rollback()
        else:
            self.commit()
        self.close()


def _ensure_column(con, table, name, definition):
    columns = {
        row[0] for row in con.execute(
            """SELECT column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name=?""",
            (table,),
        ).fetchall()
    }
    if name not in columns:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def initialize_database(connection):
    connection.executescript(SCHEMA)
    migrations = {
        "staff": [("first_name", "TEXT"), ("last_name", "TEXT"), ("manager_title", "TEXT"),
                  ("active", "INTEGER NOT NULL DEFAULT 1"),
                  ("active_from", "TEXT"), ("inactive_from", "TEXT"),
                  ("directory_added_at", "DATE"),
                  ("employment_start_month", "SMALLINT"), ("employment_start_year", "SMALLINT"),
                  ("pdf_name_override", "TEXT")],
        "lines": [("active_from", "TEXT"), ("inactive_from", "TEXT"),
                  ("internet_allocated_gb", "NUMERIC(12,3)"),
                  ("call_minutes_allocated", "NUMERIC(12,2)")],
        "line_bills": [("owner_per_number", "TEXT"), ("pdf_alt_path", "TEXT")],
        "declarations": [
            ("reminder_sent_at", "TEXT"),
            ("reminder_attempted_at", "TEXT"),
            ("reminder_error", "TEXT"),
        ],
        "dashboard_charts": [("per_number", "TEXT")],
    }
    for table, columns in migrations.items():
        for name, definition in columns:
            _ensure_column(connection, table, name, definition)
    connection.execute("""UPDATE staff AS s SET directory_added_at=(
        SELECT MIN(a.at)::date FROM audit_log a
        WHERE a.action='edit_staff' AND a.detail=s.per_number)
        WHERE directory_added_at IS NULL""")
    connection.execute("UPDATE staff SET directory_added_at=CURRENT_DATE WHERE directory_added_at IS NULL")
    connection.execute("ALTER TABLE staff ALTER COLUMN directory_added_at SET DEFAULT CURRENT_DATE")
    connection.execute("ALTER TABLE staff ALTER COLUMN directory_added_at SET NOT NULL")
    connection.execute("""UPDATE line_bills SET owner_per_number=(
        SELECT per_number FROM lines WHERE lines.phone=line_bills.phone)
        WHERE owner_per_number IS NULL""")
    from .auth import seed_security_data

    seed_security_data(connection)
    connection.commit()


def connect(url=None, initialize=True):
    url = url or os.environ.get("TTBILL_DATABASE_URL")
    if not url:
        raise RuntimeError("Set TTBILL_DATABASE_URL to a PostgreSQL connection URL.")
    parts = urlsplit(url)
    neon_host = (parts.hostname or "").lower().endswith(".neon.tech")
    if neon_host:
        query = parse_qsl(parts.query, keep_blank_values=True)
        ssl_modes = [value.lower() for key, value in query if key == "sslmode"]
        if "disable" in ssl_modes:
            raise RuntimeError("Neon connections must use TLS; remove sslmode=disable from the connection URL.")
        if not ssl_modes:
            query.append(("sslmode", "require"))
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    import psycopg

    connection = PostgresConnection(psycopg.connect(url, prepare_threshold=None) if neon_host else psycopg.connect(url))
    try:
        if initialize:
            initialize_database(connection)
    except Exception:
        connection.rollback()
        connection.close()
        raise
    return connection


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def log(con, action, detail):
    con.execute("INSERT INTO audit_log(at,action,detail) VALUES(?,?,?)", (now(), action, detail))


def save_invoice(con, month, parsed):
    if not parsed.get("invoice_no"):
        raise ValueError("Invoice number is missing; the invoice cannot be safely stored.")
    con.execute(
        "INSERT INTO invoices(month,file_name,invoice_no,total_ht,sum_lines,warnings,uploaded_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(invoice_no) DO UPDATE SET month=excluded.month,file_name=excluded.file_name,"
        "total_ht=excluded.total_ht,sum_lines=excluded.sum_lines,warnings=excluded.warnings",
        (month, parsed["file"], parsed["invoice_no"], parsed["total_ht"], parsed["sum_lines"],
         json.dumps(parsed["warnings"]), now()))
    return con.execute("SELECT id FROM invoices WHERE invoice_no=?", (parsed["invoice_no"],)).fetchone()[0]


def rng(r):
    return f"{r[0]}-{r[1]}" if r else None


def save_line_bill(con, month, phone, invoice_id, rec, owner_per_number=None):
    con.execute("""INSERT INTO line_bills(month,phone,invoice_id,owner_per_number,"E","F","G","H","I","J","K","L","U","V","W",
        abonnements,consommations,remises,sections,header_clips)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(month,phone) DO UPDATE SET invoice_id=excluded.invoice_id,
        owner_per_number=excluded.owner_per_number,"E"=excluded."E","F"=excluded."F",
        "G"=excluded."G","H"=excluded."H","I"=excluded."I","J"=excluded."J",
        "K"=excluded."K","L"=excluded."L","U"=excluded."U","V"=excluded."V","W"=excluded."W",
        abonnements=excluded.abonnements,consommations=excluded.consommations,remises=excluded.remises,
        sections=excluded.sections,header_clips=excluded.header_clips""",
        (month, phone, invoice_id, owner_per_number, rec.get("E"), rec.get("F"), rec.get("G"), rec.get("H"),
         rec.get("I"), rec.get("J"), rec.get("K"), rec.get("L"), rng(rec.get("U")), rng(rec.get("V")),
         rec.get("W"), rec.get("abonnements"), rec.get("consommations"), rec.get("remises"),
         json.dumps(rec.get("sections")), json.dumps(rec.get("header_clips"))))
    return con.execute("SELECT id FROM line_bills WHERE month=? AND phone=?", (month, phone)).fetchone()[0]


def _month_bounds(month):
    start = dt.date.fromisoformat(f"{month}-01")
    if start.month == 12:
        next_month = dt.date(start.year + 1, 1, 1)
    else:
        next_month = dt.date(start.year, start.month + 1, 1)
    return start, next_month - dt.timedelta(days=1)


def active_during_month(active, active_from, inactive_from, month):
    """Check whether an account was eligible during any day of an invoice month.

    inactive_from is the last active calendar day, inclusive. Monthly bills
    are not prorated when a date falls within a billing month.
    """
    if not active and not inactive_from:
        return False
    return active_period_overlaps(active_from, inactive_from, month)


def active_period_overlaps(active_from, inactive_from, month):
    """Check date bounds without considering a current active/inactive switch."""
    start, end = _month_bounds(month)
    try:
        first = dt.date.fromisoformat(str(active_from)[:10]) if active_from else None
        last = dt.date.fromisoformat(str(inactive_from)[:10]) if inactive_from else None
    except ValueError as error:
        raise ValueError("Active dates must use YYYY-MM-DD format.") from error
    if first and last and last < first:
        raise ValueError("The last active day cannot be before the active-from date.")
    if first and first > end:
        return False
    if last and last < start:
        return False
    return True


def lines_for_month(con, month):
    """Return registered lines that overlap a month and their owner snapshot."""
    rows = con.execute("""SELECT l.*,s.name AS staff_name,s.first_name AS staff_first_name,
        s.last_name AS staff_last_name,s.manager_title,s.pdf_name_override,s.email,s.is_manager,s.active AS staff_active,
        s.active_from AS staff_active_from,s.inactive_from AS staff_inactive_from
        FROM lines l LEFT JOIN staff s ON s.per_number=l.per_number ORDER BY l.phone""").fetchall()
    out = []
    for row in rows:
        if not active_during_month(row["active"], row["active_from"], row["inactive_from"], month):
            continue
        if row["staff_active"] is not None and not active_during_month(
            row["staff_active"], row["staff_active_from"], row["staff_inactive_from"], month
        ):
            continue
        out.append(row)
    return out


def month_view(con, month):
    rows = con.execute("""
      SELECT lb.*, l.display_name, l.file_tag, l.plan,
             l.active_from AS line_active_from,l.inactive_from AS line_inactive_from,
             COALESCE(lb.owner_per_number,l.per_number) AS per_number,
             s.name AS staff_name, s.email, s.is_manager,
             s.active_from AS staff_active_from,s.inactive_from AS staff_inactive_from,
             d.sent_at, d.replied_at, d.declared_voice, d.note,
             d.reminder_sent_at, d.reminder_attempted_at, d.reminder_error,
             x.amount AS "P", x.rule, x.warning
      FROM line_bills lb JOIN lines l ON l.phone=lb.phone
      LEFT JOIN staff s ON s.per_number=COALESCE(lb.owner_per_number,l.per_number)
      LEFT JOIN declarations d ON d.line_bill_id=lb.id
      LEFT JOIN deductions x ON x.line_bill_id=lb.id
      WHERE lb.month=? ORDER BY l.phone""", (month,)).fetchall()
    return [row for row in rows
            if active_period_overlaps(row["line_active_from"], row["line_inactive_from"], month)
            and active_period_overlaps(row["staff_active_from"], row["staff_inactive_from"], month)]


def available_months(con):
    return [row[0] for row in con.execute("SELECT DISTINCT month FROM line_bills ORDER BY month DESC")]
