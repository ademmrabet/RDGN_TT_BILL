"""Bill email delivery through Microsoft Graph or authenticated SMTP."""
import base64
import os
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import quote

from .phones import format_tunisian_phone


DEFAULT_SENDER = "Phonebilling@afdb.org"


def _value(config, key, env_key, default=""):
    if config is not None:
        return str(config.get(key, default) or "").strip()
    return str(os.environ.get(env_key, default) or "").strip()


def mail_provider(config=None):
    return _value(config, "provider", "TTBILL_MAIL_PROVIDER", "graph").lower()


def graph_configured(config=None):
    return all(_value(config, key, env) for key, env in (
        ("graph_tenant_id", "TTBILL_GRAPH_TENANT_ID"),
        ("graph_client_id", "TTBILL_GRAPH_CLIENT_ID"),
        ("graph_client_secret", "TTBILL_GRAPH_CLIENT_SECRET"),
    ))


def smtp_configured(config=None):
    try:
        port = int(_value(config, "smtp_port", "TTBILL_SMTP_PORT", "587"))
    except ValueError:
        return False
    return bool(
        _value(config, "smtp_host", "TTBILL_SMTP_HOST", "smtp.gmail.com")
        and 1 <= port <= 65535
        and _value(config, "smtp_username", "TTBILL_SMTP_USERNAME")
        and _value(config, "smtp_password", "TTBILL_SMTP_PASSWORD")
    )


def mail_configured(config=None):
    provider = mail_provider(config)
    if provider == "graph":
        return graph_configured(config)
    if provider == "smtp":
        return smtp_configured(config)
    return False


def default_sender(config=None):
    configured = _value(config, "sender", "TTBILL_SENDER")
    if configured:
        return configured
    if mail_provider(config) == "smtp":
        return _value(config, "smtp_username", "TTBILL_SMTP_USERNAME") or DEFAULT_SENDER
    return DEFAULT_SENDER


def graph_access_token(config=None):
    if not graph_configured(config):
        raise RuntimeError(
            "Microsoft Graph is not configured. Set TTBILL_GRAPH_TENANT_ID, "
            "TTBILL_GRAPH_CLIENT_ID, and TTBILL_GRAPH_CLIENT_SECRET."
        )
    import requests

    tenant = _value(config, "graph_tenant_id", "TTBILL_GRAPH_TENANT_ID")
    response = requests.post(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data={
            "client_id": _value(config, "graph_client_id", "TTBILL_GRAPH_CLIENT_ID"),
            "client_secret": _value(config, "graph_client_secret", "TTBILL_GRAPH_CLIENT_SECRET"),
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def body_for(row, month, reminder=False):
    I, J, K, L = (float(row[k] or 0.0) for k in "IJKL")
    is_manager = bool(row["is_manager"])
    name = row["staff_name"] or row["display_name"] or "Bonjour"
    if is_manager:
        voice, auto = I + K, J + L
        voice_label = "Consommation voix à examiner, y compris appels à l'étranger"
        auto_label = "Data Mobile et Roaming Data déduits automatiquement"
    else:
        voice, auto = I, J + K + L
        voice_label = "Consommation voix à examiner"
        auto_label = "Data Mobile, Roaming voix / SMS et Roaming Data déduits automatiquement"
    if reminder:
        lead = "Nous vous rappelons de nous transmettre votre déclaration de communications voix à caractère privé."
    else:
        lead = "Veuillez trouver ci-joint votre facture Tunisie Telecom."
    return (
        f"Bonjour {name},\n\n{lead}\n\n"
        f"- {voice_label} : {voice:.3f} DT\n"
        f"- {auto_label} : {auto:.3f} DT\n\n"
        "Merci de nous indiquer le montant de vos communications voix à caractère privé. "
        "Sans réponse, aucun montant déclaré de voix ne sera ajouté; les composantes automatiques restent déduites.\n\n"
        "Cordialement,\nRDGN IT Team"
    )


def _email_message(row, month, sender, pdf_path, reminder=False):
    phone = format_tunisian_phone(row["phone"])
    if not row["email"]:
        raise ValueError(f"No email address is recorded for phone {phone}.")
    if not pdf_path or not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"The PDF bill for phone {phone} could not be found.")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = row["email"]
    prefix = "Rappel — " if reminder else ""
    message["Subject"] = f"{prefix}Facture Tunisie Telecom {month} - {phone}"
    message.set_content(body_for(row, month, reminder=reminder))
    with open(pdf_path, "rb") as source:
        message.add_attachment(source.read(), maintype="application", subtype="pdf",
                               filename=os.path.basename(pdf_path))
    return message


def make_eml(row, month, sender, out_dir, pdf_path=None, reminder=False):
    """Create a draft file. Draft creation never marks the bill as transmitted."""
    pdf_path = pdf_path or row["pdf_path"]
    message = _email_message(row, month, sender, pdf_path, reminder=reminder)
    os.makedirs(out_dir, exist_ok=True)
    suffix = "_reminder" if reminder else ""
    out_path = os.path.join(out_dir, os.path.basename(pdf_path).replace(".pdf", f"{suffix}.eml"))
    with open(out_path, "wb") as target:
        target.write(bytes(message))
    return out_path


def send_graph(row, month, sender=None, token=None, pdf_path=None, reminder=False, config=None):
    """Send one bill through Graph. Caller records sent dates only after success."""
    import requests

    sender = sender or default_sender(config)
    token = token or graph_access_token(config)
    pdf_path = pdf_path or row["pdf_path"]
    message = _email_message(row, month, sender, pdf_path, reminder=reminder)
    attachment = message.get_payload()[-1]
    payload = {
        "message": {
            "subject": str(message["Subject"]),
            "body": {"contentType": "Text", "content": body_for(row, month, reminder=reminder)},
            "toRecipients": [{"emailAddress": {"address": row["email"]}}],
            "attachments": [{
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": attachment.get_filename(),
                "contentBytes": base64.b64encode(attachment.get_content()).decode("ascii"),
            }],
        },
        "saveToSentItems": True,
    }
    url = f"https://graph.microsoft.com/v1.0/users/{quote(sender, safe='')}/sendMail"
    response = requests.post(url, headers={"Authorization": f"Bearer {token}"}, json=payload, timeout=60)
    response.raise_for_status()
    return True


def send_smtp(row, month, sender=None, pdf_path=None, reminder=False, config=None):
    if not smtp_configured(config):
        raise RuntimeError(
            "Gmail SMTP is not configured. Set TTBILL_SMTP_USERNAME and TTBILL_SMTP_PASSWORD."
        )
    sender = sender or default_sender(config)
    host = _value(config, "smtp_host", "TTBILL_SMTP_HOST", "smtp.gmail.com")
    port = int(_value(config, "smtp_port", "TTBILL_SMTP_PORT", "587"))
    username = _value(config, "smtp_username", "TTBILL_SMTP_USERNAME")
    password = _value(config, "smtp_password", "TTBILL_SMTP_PASSWORD").replace(" ", "")
    message = _email_message(row, month, sender, pdf_path, reminder=reminder)
    with smtplib.SMTP(host, port, timeout=60) as server:
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
        server.login(username, password)
        server.send_message(message)
    return True


def send_email(row, month, sender=None, pdf_path=None, reminder=False, config=None):
    provider = mail_provider(config)
    if not mail_configured(config):
        raise RuntimeError(f"Email delivery is not configured for provider '{provider}'.")
    if provider == "smtp":
        return send_smtp(row, month, sender=sender, pdf_path=pdf_path, reminder=reminder, config=config)
    if provider == "graph":
        return send_graph(row, month, sender=sender, pdf_path=pdf_path, reminder=reminder, config=config)
    raise RuntimeError("TTBILL_MAIL_PROVIDER must be 'graph' or 'smtp'.")


def send_test_email(recipient, config):
    if not mail_configured(config):
        raise RuntimeError("Complete the selected mail provider settings before sending a test.")
    provider = mail_provider(config)
    sender = default_sender(config)
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = "TT Bills mailbox configuration test"
    message.set_content("This test confirms that the TT Bills service can send email using the configured mailbox.")
    if provider == "smtp":
        host = _value(config, "smtp_host", "TTBILL_SMTP_HOST", "smtp.gmail.com")
        port = int(_value(config, "smtp_port", "TTBILL_SMTP_PORT", "587"))
        username = _value(config, "smtp_username", "TTBILL_SMTP_USERNAME")
        password = _value(config, "smtp_password", "TTBILL_SMTP_PASSWORD").replace(" ", "")
        with smtplib.SMTP(host, port, timeout=60) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            server.login(username, password)
            server.send_message(message)
        return True
    if provider == "graph":
        import requests

        token = graph_access_token(config)
        payload = {
            "message": {
                "subject": str(message["Subject"]),
                "body": {"contentType": "Text", "content": message.get_content()},
                "toRecipients": [{"emailAddress": {"address": recipient}}],
            },
            "saveToSentItems": True,
        }
        url = f"https://graph.microsoft.com/v1.0/users/{quote(sender, safe='')}/sendMail"
        response = requests.post(url, headers={"Authorization": f"Bearer {token}"}, json=payload, timeout=60)
        response.raise_for_status()
        return True
    raise RuntimeError("Mail provider must be Graph or SMTP.")
