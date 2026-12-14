import sqlite3, json, datetime as dt

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff(
  per_number TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT,
  is_manager INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS lines(
  phone TEXT PRIMARY KEY, plan TEXT, per_number TEXT REFERENCES staff(per_number),
  display_name TEXT, file_tag TEXT, file_label TEXT, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, month TEXT, file_name TEXT, invoice_no TEXT UNIQUE,
  total_ht REAL, sum_lines REAL, warnings TEXT, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS line_bills(
  id INTEGER PRIMARY KEY, month TEXT, phone TEXT REFERENCES lines(phone), invoice_id INTEGER,
  E INTEGER, F INTEGER, G REAL, H REAL, I REAL, J REAL, K REAL, L REAL,
  U TEXT, V TEXT, W TEXT, abonnements REAL, consommations REAL, remises REAL,
  sections TEXT, header_clips TEXT, pdf_path TEXT, UNIQUE(month, phone));
CREATE TABLE IF NOT EXISTS declarations(
  line_bill_id INTEGER PRIMARY KEY REFERENCES line_bills(id),
  sent_at TEXT, replied_at TEXT, declared_voice REAL, note TEXT);
CREATE TABLE IF NOT EXISTS deductions(
  line_bill_id INTEGER PRIMARY KEY REFERENCES line_bills(id),
  amount REAL, rule TEXT, warning TEXT, is_manager INTEGER, computed_at TEXT);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, at TEXT, action TEXT, detail TEXT);
"""


def connect(path="ttbill.db"):
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def log(con, action, detail):
    con.execute("INSERT INTO audit_log(at,action,detail) VALUES(?,?,?)", (now(), action, detail))


def save_invoice(con, month, parsed):
    con.execute(
        "INSERT INTO invoices(month,file_name,invoice_no,total_ht,sum_lines,warnings,uploaded_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(invoice_no) DO UPDATE SET month=excluded.month,total_ht=excluded.total_ht,"
        "sum_lines=excluded.sum_lines,warnings=excluded.warnings",
        (month, parsed["file"], parsed["invoice_no"], parsed["total_ht"], parsed["sum_lines"],
         json.dumps(parsed["warnings"]), now()))
    return con.execute("SELECT id FROM invoices WHERE invoice_no=?", (parsed["invoice_no"],)).fetchone()[0]


def rng(r):
    return f"{r[0]}-{r[1]}" if r else None


def save_line_bill(con, month, phone, invoice_id, rec):
    con.execute("""INSERT INTO line_bills(month,phone,invoice_id,E,F,G,H,I,J,K,L,U,V,W,abonnements,consommations,remises,sections,header_clips)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(month,phone) DO UPDATE SET invoice_id=excluded.invoice_id,E=excluded.E,F=excluded.F,G=excluded.G,H=excluded.H,
        I=excluded.I,J=excluded.J,K=excluded.K,L=excluded.L,U=excluded.U,V=excluded.V,W=excluded.W,abonnements=excluded.abonnements,
        consommations=excluded.consommations,remises=excluded.remises,sections=excluded.sections,header_clips=excluded.header_clips""",
        (month, phone, invoice_id, rec.get("E"), rec.get("F"), rec.get("G"), rec.get("H"), rec.get("I"), rec.get("J"),
         rec.get("K"), rec.get("L"), rng(rec.get("U")), rng(rec.get("V")), rec.get("W"), rec.get("abonnements"),
         rec.get("consommations"), rec.get("remises"), json.dumps(rec.get("sections")), json.dumps(rec.get("header_clips"))))
    return con.execute("SELECT id FROM line_bills WHERE month=? AND phone=?", (month, phone)).fetchone()[0]


def month_view(con, month):
    return con.execute("""
      SELECT lb.*, l.display_name, l.file_tag, s.per_number, s.name AS staff_name, s.email, s.is_manager,
             d.sent_at, d.replied_at, d.declared_voice, x.amount AS P, x.rule, x.warning
      FROM line_bills lb JOIN lines l ON l.phone=lb.phone LEFT JOIN staff s ON s.per_number=l.per_number
      LEFT JOIN declarations d ON d.line_bill_id=lb.id LEFT JOIN deductions x ON x.line_bill_id=lb.id
      WHERE lb.month=? ORDER BY l.rowid""", (month,)).fetchall()
