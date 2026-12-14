"""End-to-end monthly processing used by both the Streamlit app and the CLI."""
import os, json, re, fitz
from .parser import parse_invoice
from .pdf_builder import build_user_pdf
from .rules import compute_deduction
from . import db


def file_label(display_name):
    n = re.sub(r"\(1er doc\)", "", display_name or "").replace("\xa0", " ").strip()
    return n.split(",")[0].split()[0].replace("'", "").upper() if n else "UNKNOWN"


def process_month(con, month, pdf_paths, out_dir):
    """Parse both TT PDFs, store E..L/U/V/W per registered line, build user PDFs."""
    os.makedirs(out_dir, exist_ok=True)
    registered = {r["phone"]: r for r in con.execute("SELECT * FROM lines WHERE active=1")}
    report = dict(month=month, invoices=[], found=[], missing=[], unregistered=[], warnings=[])
    found = set()
    for path in pdf_paths:
        parsed = parse_invoice(path)
        inv_id = db.save_invoice(con, month, parsed)
        report["invoices"].append(dict(file=os.path.basename(path), invoice_no=parsed["invoice_no"],
                                       total_ht=parsed["total_ht"], sum_lines=parsed["sum_lines"]))
        report["warnings"] += [f"{os.path.basename(path)}: {w}" for w in parsed["warnings"]]
        src = fitz.open(path)
        for phone, rec in parsed["lines"].items():
            if phone not in registered:
                report["unregistered"].append(phone)
                continue
            if not rec.get("E") or rec.get("G") is None:
                report["warnings"].append(f"{phone}: incomplete record (summary or detail pages missing)")
                continue
            lb_id = db.save_line_bill(con, month, phone, inv_id, rec)
            label = registered[phone]["file_label"] or file_label(registered[phone]["display_name"])
            name = f"{month.replace('-', '')} - {label}.pdf"
            pdf = build_user_pdf(src, rec, os.path.join(out_dir, name))
            con.execute("UPDATE line_bills SET pdf_path=? WHERE id=?", (pdf, lb_id))
            found.add(phone)
    report["found"] = sorted(found)
    report["missing"] = sorted(set(registered) - found)
    db.log(con, "process_month", json.dumps(dict(month=month, files=[os.path.basename(p) for p in pdf_paths])))
    con.commit()
    return report


def recompute(con, month):
    for r in db.month_view(con, month):
        replied = bool(r["replied_at"])
        P, rule, warn = compute_deduction(dict(r), replied, r["declared_voice"], bool(r["is_manager"]))
        con.execute("""INSERT INTO deductions(line_bill_id,amount,rule,warning,is_manager,computed_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(line_bill_id) DO UPDATE SET amount=excluded.amount,rule=excluded.rule,warning=excluded.warning,
            is_manager=excluded.is_manager,computed_at=excluded.computed_at""",
                    (r["id"], P, rule, warn, int(bool(r["is_manager"])), db.now()))
    con.commit()


def export_deductions(con, month, path):
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = month
    ws.append(["Per Number", "Phone Number", "Staff Name", "Amount for deduction", "Amount recieved in bill", "CC", None])
    for c in ws[1][:6]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="1F4E78")
    for r in db.month_view(con, month):
        ws.append([r["per_number"], int(r["phone"]), r["staff_name"] or r["display_name"], r["P"], r["G"], None, 5342])
        for col in "DE":
            ws[f"{col}{ws.max_row}"].number_format = "#,##0.000"
    for col, w in zip("ABCDEFG", [13, 13, 32, 18, 20, 8, 8]):
        ws.column_dimensions[col].width = w
    wb.save(path)
    return path
