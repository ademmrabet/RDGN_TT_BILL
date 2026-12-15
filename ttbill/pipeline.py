"""Monthly processing, deduction recomputation, and payroll export."""
import json
import os
import re

import fitz

from . import db
from .parser import parse_invoice
from .pdf_builder import build_user_pdf
from .phones import format_tunisian_phone, normalize_tunisian_phone
from .rules import compute_deduction


class InvoiceValidationError(ValueError):
    """Raised when an uploaded invoice fails a reconciliation check."""


def file_label(display_name):
    value = re.sub(r"\(1er doc\)", "", display_name or "").replace("\xa0", " ").strip()
    return value.split(",")[0].split()[0].replace("'", "").upper() if value else "UNKNOWN"


def _safe_name(value):
    value = str(value or "UNKNOWN").replace("\xa0", " ")
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return value or "UNKNOWN"


def _staff_name_parts(owner):
    first_name = str(owner.get("staff_first_name") or "").strip()
    last_name = str(owner.get("staff_last_name") or "").strip()
    full_name = str(owner.get("staff_name") or owner.get("display_name") or "").strip()
    parts = full_name.split(maxsplit=1)
    if not first_name and parts:
        first_name = parts[0]
    if not last_name and len(parts) > 1:
        last_name = parts[1]
    return first_name, last_name


def _pdf_name_label(owner):
    custom_label = str(owner.get("pdf_name_override") or "").strip()
    if custom_label:
        return custom_label
    first_name, last_name = _staff_name_parts(owner)
    if owner.get("is_manager"):
        title = str(owner.get("manager_title") or "").strip()
        return f"{title} {last_name}".strip()
    return first_name or "UNKNOWN"


def _validate_month(month):
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month or ""):
        raise ValueError("Enter the billing month in YYYY-MM format.")


def process_month(con, month, pdf_paths, out_dir):
    """Parse the monthly TT PDFs, validate totals, and build active user bills."""
    _validate_month(month)
    if len(pdf_paths) != 2:
        raise InvoiceValidationError("Upload both Tunisie Telecom global invoices before processing.")
    os.makedirs(out_dir, exist_ok=True)
    registered_rows = db.lines_for_month(con, month)
    registered = {}
    phone_by_user = {}
    for row in registered_rows:
        try:
            phone_key = normalize_tunisian_phone(row["phone"])
        except ValueError as error:
            raise InvoiceValidationError(
                f"Registered phone {row['phone']} is invalid. "
                "Correct or delete it before processing this month."
            ) from error
        if phone_key in registered:
            raise InvoiceValidationError(
                f"More than one registered entry resolves to {format_tunisian_phone(phone_key)}. "
                "Delete the duplicate before processing."
            )
        per_number = row.get("per_number")
        if row.get("is_manager"):
            _, last_name = _staff_name_parts(row)
            if row.get("manager_title") not in {"MR.", "Mme."} or not last_name:
                raise InvoiceValidationError(
                    f"Set this manager's title (MR. or Mme.) and last name in the staff profile before processing: "
                    f"{row.get('staff_name') or per_number}."
                )
        if per_number and per_number in phone_by_user:
            raise InvoiceValidationError(
                f"User {per_number} has multiple active numbers: {format_tunisian_phone(phone_by_user[per_number])} and "
                f"{format_tunisian_phone(phone_key)}. "
                "Delete the mistaken assignment before processing."
            )
        if per_number:
            phone_by_user[per_number] = phone_key
        registered[phone_key] = row
    report = dict(month=month, invoices=[], found=[], missing=[], unregistered=[], warnings=[])
    parsed_files = []
    invoice_numbers = set()

    # Validate both files before writing any invoice or line rows.
    for path in pdf_paths:
        parsed = parse_invoice(path)
        file_name = os.path.basename(path)
        if not parsed.get("invoice_no"):
            raise InvoiceValidationError(f"{file_name}: invoice number was not detected.")
        if parsed["invoice_no"] in invoice_numbers:
            raise InvoiceValidationError(f"{file_name}: duplicate invoice number {parsed['invoice_no']}.")
        invoice_numbers.add(parsed["invoice_no"])
        if parsed.get("total_ht") is None:
            raise InvoiceValidationError(f"{file_name}: invoice Total HT was not detected.")
        if abs((parsed.get("sum_lines") or 0.0) - parsed["total_ht"]) > 0.01:
            raise InvoiceValidationError(
                f"{file_name}: extracted line totals {parsed.get('sum_lines', 0):.3f} DT do not match "
                f"invoice total {parsed['total_ht']:.3f} DT. No records were saved."
            )
        if parsed.get("warnings"):
            details = "\n".join(f"• {warning}" for warning in parsed["warnings"])
            raise InvoiceValidationError(f"{file_name}: reconciliation warnings prevent processing:\n{details}")
        parsed_files.append((path, parsed))
        report["invoices"].append(dict(file=file_name, invoice_no=parsed["invoice_no"],
                                        total_ht=parsed["total_ht"], sum_lines=parsed["sum_lines"]))

    numbers_seen = set()
    for _, parsed in parsed_files:
        for phone, rec in parsed["lines"].items():
            if phone in numbers_seen:
                raise InvoiceValidationError(f"Phone {phone} appears in both uploaded invoices.")
            numbers_seen.add(phone)
            if phone in registered and (not rec.get("E") or not rec.get("F") or rec.get("G") is None):
                missing = []
                if not rec.get("E") or not rec.get("F"):
                    missing.append("detail page range")
                if rec.get("G") is None:
                    missing.append("summary total")
                file_name = os.path.basename(parsed.get("file") or "invoice PDF")
                raise InvoiceValidationError(
                    f"{file_name}: {format_tunisian_phone(phone)} is registered for {month}, but the parser did not "
                    f"detect the {' and '.join(missing)}. No records were saved."
                )

    found = set()
    label_counts = {}
    for _, parsed in parsed_files:
        for phone in parsed["lines"]:
            if phone in registered:
                label = _pdf_name_label(registered[phone])
                key = label.casefold()
                label_counts[key] = label_counts.get(key, 0) + 1
    used_names = set()
    for path, parsed in parsed_files:
        invoice_id = db.save_invoice(con, month, parsed)
        src = fitz.open(path)
        try:
            for phone, rec in parsed["lines"].items():
                if phone not in registered:
                    report["unregistered"].append(phone)
                    continue
                owner = registered[phone]
                line_bill_id = db.save_line_bill(con, month, owner["phone"], invoice_id, rec, owner["per_number"])
                label = _pdf_name_label(owner)
                month_label = month.replace("-", "")
                basename = _safe_name(f"{month_label} - {label}")
                if label_counts.get(label.casefold(), 0) > 1 or basename.casefold() in used_names:
                    basename = f"{basename} ({_safe_name(phone)})"
                used_names.add(basename.casefold())
                pdf_path = os.path.join(out_dir, f"{basename}.pdf")
                alt_path = os.path.join(out_dir, f"{basename}_breakdown.pdf")
                build_user_pdf(src, rec, pdf_path)
                build_user_pdf(src, rec, alt_path, highlight={
                    "month": month,
                    "name": owner["staff_name"] or owner["display_name"],
                    "phone": format_tunisian_phone(phone),
                    "is_manager": bool(owner["is_manager"]),
                })
                con.execute("UPDATE line_bills SET pdf_path=?,pdf_alt_path=? WHERE id=?",
                            (pdf_path, alt_path, line_bill_id))
                found.add(phone)
        finally:
            src.close()

    report["found"] = sorted(found)
    report["missing"] = sorted(set(registered) - found)
    report["unregistered"] = sorted(set(report["unregistered"]))
    db.log(con, "process_month", json.dumps(dict(month=month, files=[os.path.basename(p) for p in pdf_paths])))
    con.commit()
    return report


def recompute(con, month):
    for row in db.month_view(con, month):
        replied = bool(row["replied_at"])
        amount, rule, warning = compute_deduction(
            dict(row), replied, row["declared_voice"], bool(row["is_manager"])
        )
        con.execute("""INSERT INTO deductions(line_bill_id,amount,rule,warning,is_manager,computed_at)
            VALUES(?,?,?,?,?,?) ON CONFLICT(line_bill_id) DO UPDATE SET amount=excluded.amount,
            rule=excluded.rule,warning=excluded.warning,is_manager=excluded.is_manager,
            computed_at=excluded.computed_at""",
                    (row["id"], amount, rule, warning, int(bool(row["is_manager"])), db.now()))
    con.commit()


def export_deductions(con, month, path):
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = month
    sheet.append(["Per Number", "Phone Number", "Staff Name", "Amount for deduction", "Amount received in bill", "CC", "Account"])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="17324D")
    for row in db.month_view(con, month):
        sheet.append([row["per_number"], str(row["phone"]), row["staff_name"] or row["display_name"],
                      row["P"], row["G"], None, 5342])
        for col in "DE":
            sheet[f"{col}{sheet.max_row}"].number_format = "#,##0.000"
    for col, width in zip("ABCDEFG", [14, 16, 32, 20, 22, 8, 12]):
        sheet.column_dimensions[col].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    workbook.save(path)
    return path
