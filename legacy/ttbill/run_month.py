"""CLI: python run_month.py 2026-01 invoice1.pdf invoice2.pdf"""
import sys, json
from ttbill import db
from ttbill.pipeline import process_month, recompute, export_deductions

month, pdfs = sys.argv[1], sys.argv[2:]
con = db.connect()
rep = process_month(con, month, pdfs, f"output/{month}")
recompute(con, month)
export_deductions(con, month, f"output/{month}/Deductions_{month}.xlsx")
print(json.dumps(rep, indent=1))
