"""Scheduled entry point: python -m ttbill.send_reminders"""
import json
import os

from . import db
from .mailer import default_sender
from .reminders import send_due_reminders


if __name__ == "__main__":
    database = os.environ.get("TTBILL_DATABASE_URL")
    if not database:
        raise RuntimeError("Set TTBILL_DATABASE_URL to the local PostgreSQL connection URL.")
    sender = default_sender()
    with db.connect(database) as con:
        result = send_due_reminders(con, sender=sender)
    print(json.dumps(result, indent=2))
