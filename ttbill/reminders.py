"""Find and send one 14-day follow-up for unanswered bills."""
import datetime as dt

from . import db
from .mailer import default_sender, mail_configured, send_email


REMINDER_AFTER_DAYS = 14
RETRY_AFTER_HOURS = 24


def pending_reminders(con, today=None, include_recent_failures=False):
    today = today or dt.date.today()
    cutoff = today - dt.timedelta(days=REMINDER_AFTER_DAYS)
    retry_before = dt.datetime.combine(today, dt.time.min) - dt.timedelta(hours=RETRY_AFTER_HOURS)
    out = []
    for month in db.available_months(con):
        for row in db.month_view(con, month):
            if not row["sent_at"] or row["replied_at"] or row["reminder_sent_at"]:
                continue
            try:
                sent_day = dt.date.fromisoformat(str(row["sent_at"])[:10])
            except ValueError:
                continue
            if sent_day > cutoff:
                continue
            attempted = row["reminder_attempted_at"]
            if attempted and not include_recent_failures:
                try:
                    attempt_time = dt.datetime.fromisoformat(attempted)
                    if attempt_time > retry_before:
                        continue
                except ValueError:
                    pass
            out.append(row)
    return out


def send_due_reminders(con, sender=None, today=None, config=None):
    if not mail_configured(config):
        raise RuntimeError("Email delivery is not configured for the selected provider.")
    sender = sender or default_sender(config)
    today = today or dt.date.today()
    due_rows = pending_reminders(con, today=today)
    sent, failed = [], []
    for row in due_rows:
        attempt_at = db.now()
        claim_cutoff = (dt.datetime.combine(today, dt.time.min) -
                        dt.timedelta(hours=RETRY_AFTER_HOURS)).isoformat(timespec="seconds")
        claim = con.execute("""UPDATE declarations SET reminder_attempted_at=?,reminder_error=NULL
            WHERE line_bill_id=? AND reminder_sent_at IS NULL AND replied_at IS NULL
            AND (reminder_attempted_at IS NULL OR reminder_attempted_at<=?)""",
                           (attempt_at, row["id"], claim_cutoff))
        claimed = claim.rowcount == 1
        con.commit()
        if not claimed:
            continue
        try:
            send_email(row, row["month"], sender=sender, pdf_path=row["pdf_path"], reminder=True, config=config)
            con.execute("""UPDATE declarations SET reminder_sent_at=?,reminder_attempted_at=?,reminder_error=NULL
                WHERE line_bill_id=?""", (today.isoformat(), attempt_at, row["id"]))
            db.log(con, "send_reminder", f"{row['id']}:{row['email']}")
            sent.append(row["id"])
        except Exception as error:
            message = str(error)[:1000]
            con.execute("""UPDATE declarations SET reminder_attempted_at=?,reminder_error=?
                WHERE line_bill_id=?""", (attempt_at, message, row["id"]))
            failed.append({"id": row["id"], "phone": row["phone"], "error": message})
        con.commit()
    return {"sent": sent, "failed": failed, "checked": len(due_rows)}
