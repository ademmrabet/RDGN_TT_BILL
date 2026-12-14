"""Email delivery. make_eml() works offline (open the .eml in Outlook and click Send).
send_graph() sends through Microsoft Graph once IT registers an app (Mail.Send)."""
import os, base64
from email.message import EmailMessage

TEMPLATE_STAFF = """Bonjour {name},

Veuillez trouver ci-joint votre facture Tunisie Telecom du mois {month}.

- Consommation voix à déclarer : {voice:.3f} DT
- Montants déduits automatiquement (Data Mobile, Roaming) : {auto:.3f} DT

Merci de nous indiquer le montant de vos communications voix à caractère privé.
Sans réponse, seuls les montants Data Mobile et Roaming seront déduits.

Cordialement,
RDGN IT Team"""

TEMPLATE_MANAGER = """Bonjour {name},

Veuillez trouver ci-joint votre facture Tunisie Telecom du mois {month}.

- Consommation voix (y compris appels à l'étranger) : {voice:.3f} DT
- Montant Data Mobile déduit automatiquement : {auto:.3f} DT

Merci de nous indiquer le montant de vos communications voix à caractère privé.
Sans réponse, seul le montant Data Mobile sera déduit.

Cordialement,
RDGN IT Team"""


def body_for(row, month):
    I, J, K, L = (row[k] or 0 for k in "IJKL")
    name = row["staff_name"] or row["display_name"]
    if row["is_manager"]:
        return TEMPLATE_MANAGER.format(name=name, month=month, voice=I + K, auto=J + L)
    return TEMPLATE_STAFF.format(name=name, month=month, voice=I, auto=J + K + L)


def make_eml(row, month, sender, out_dir):
    msg = EmailMessage()
    msg["From"], msg["To"] = sender, row["email"] or ""
    msg["Subject"] = f"Facture Tunisie Telecom {month} - {row['phone']}"
    msg["X-Unsent"] = "1"            # Outlook opens it as a draft ready to send
    msg.set_content(body_for(row, month))
    with open(row["pdf_path"], "rb") as f:
        msg.add_attachment(f.read(), maintype="application", subtype="pdf", filename=os.path.basename(row["pdf_path"]))
    path = os.path.join(out_dir, os.path.basename(row["pdf_path"]).replace(".pdf", ".eml"))
    with open(path, "wb") as f:
        f.write(bytes(msg))
    return path


def send_graph(row, month, sender, token):
    import requests
    with open(row["pdf_path"], "rb") as f:
        att = base64.b64encode(f.read()).decode()
    payload = {"message": {
        "subject": f"Facture Tunisie Telecom {month} - {row['phone']}",
        "body": {"contentType": "Text", "content": body_for(row, month)},
        "toRecipients": [{"emailAddress": {"address": row["email"]}}],
        "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment",
                         "name": os.path.basename(row["pdf_path"]), "contentBytes": att}]},
        "saveToSentItems": True}
    r = requests.post(f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail",
                      headers={"Authorization": f"Bearer {token}"}, json=payload, timeout=60)
    r.raise_for_status()
