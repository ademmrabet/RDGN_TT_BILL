import base64

import requests

from ttbill.mailer import send_graph, send_smtp


def test_graph_delivery_contains_pdf_and_recipient(monkeypatch, tmp_path):
    pdf_path = tmp_path / "bill.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\nexample bill")
    row = {
        "phone": "99123456", "email": "alice@example.org", "staff_name": "Alice Example",
        "display_name": "Alice Example", "is_manager": False, "I": 10, "J": 5, "K": 2, "L": 1,
    }
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

    def fake_post(url, headers, json, timeout):
        captured.update(url=url, headers=headers, payload=json, timeout=timeout)
        return Response()

    monkeypatch.setattr(requests, "post", fake_post)
    assert send_graph(row, "2026-01", sender="Phonebilling@example.org", token="test-token", pdf_path=str(pdf_path))
    assert captured["url"].endswith("/users/Phonebilling%40example.org/sendMail")
    assert captured["headers"]["Authorization"] == "Bearer test-token"
    message = captured["payload"]["message"]
    assert message["subject"].endswith("+216 99 123 456")
    assert message["toRecipients"][0]["emailAddress"]["address"] == "alice@example.org"
    attachment = message["attachments"][0]
    assert attachment["name"] == "bill.pdf"
    assert base64.b64decode(attachment["contentBytes"]) == b"%PDF-1.4\nexample bill"


def test_gmail_smtp_delivery_uses_tls_app_password_and_attachment(monkeypatch, tmp_path):
    pdf_path = tmp_path / "bill.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\nexample bill")
    row = {
        "phone": "99123456", "email": "alice@example.org", "staff_name": "Alice Example",
        "display_name": "Alice Example", "is_manager": False, "I": 10, "J": 5, "K": 2, "L": 1,
    }
    for key, value in {
        "TTBILL_MAIL_PROVIDER": "smtp",
        "TTBILL_SENDER": "tester@gmail.com",
        "TTBILL_SMTP_HOST": "smtp.gmail.com",
        "TTBILL_SMTP_PORT": "587",
        "TTBILL_SMTP_USERNAME": "tester@gmail.com",
        "TTBILL_SMTP_PASSWORD": "abcd efgh ijkl mnop",
    }.items():
        monkeypatch.setenv(key, value)
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            captured.update(host=host, port=port, timeout=timeout)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def ehlo(self):
            captured["ehlo"] = True

        def starttls(self, context):
            captured["tls"] = context

        def login(self, username, password):
            captured["credentials"] = username, password

        def send_message(self, message):
            captured["message"] = message

    monkeypatch.setattr("ttbill.mailer.smtplib.SMTP", FakeSMTP)
    assert send_smtp(row, "2026-01", pdf_path=str(pdf_path))
    message = captured["message"]
    assert captured["host"] == "smtp.gmail.com"
    assert captured["port"] == 587
    assert captured["credentials"] == ("tester@gmail.com", "abcdefghijklmnop")
    assert message["From"] == "tester@gmail.com"
    assert message["To"] == "alice@example.org"
    assert message.get_payload()[-1].get_filename() == "bill.pdf"
