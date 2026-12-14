"""Parse Tunisie Telecom monthly GLOBAL invoices (text PDFs) into per-line records."""
import re
import fitz  # PyMuPDF

from .phones import (
    PHONE_PATTERN,
    find_detail_phone,
    find_tunisian_phone,
    is_phone_label,
    normalize_tunisian_phone,
)

AMT_RE = re.compile(r"^-?\d{1,3}(?: \d{3})*,\d{3}$")
AMOUNT_TEXT_RE = re.compile(r"(?<![\d,])-?\d[\d ]*,\d{3}(?!\d)")
DETAIL_MARKER_RE = re.compile(r"Vos\s+r.{0,2}f.{0,2}rences", re.IGNORECASE)
SUMMARY_HEADER_RE = re.compile(r"D.{0,2}tails\s+de\s+votre\s+facture", re.IGNORECASE)
VOICE_SMS_DETAIL_RE = re.compile(
    r"Communications?\s+(?:Nationales?|Internationales?)|N.{0,2}\s*appel|SMS\b",
    re.IGNORECASE,
)


def is_voice_sms_detail_page(text):
    """Pages with calls or SMS details must survive data-page trimming."""
    return VOICE_SMS_DETAIL_RE.search(str(text or "")) is not None


def to_num(s):
    if s is None:
        return None
    s = str(s).replace("\xa0", " ").strip()
    if not s:
        return None
    return float(s.replace(" ", "").replace(",", "."))


def _lines(page, ytol=3.5):
    """Group words into visual lines -> list of dict(y0, y1, x0, label, amount)."""
    words = sorted(page.get_text("words"), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    groups, cur, cy = [], [], None
    for w in words:
        yc = (w[1] + w[3]) / 2
        if cy is None or abs(yc - cy) <= ytol:
            cur.append(w)
            cy = yc if cy is None else cy
        else:
            groups.append(cur)
            cur, cy = [w], yc
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        g = sorted(g, key=lambda w: w[0])
        lab = [w for w in g if w[0] < 340]
        amt = " ".join(w[4] for w in g if w[0] >= 430)
        out.append(dict(
            y0=min(w[1] for w in g), y1=max(w[3] for w in g),
            x0=lab[0][0] if lab else g[0][0],
            label=" ".join(w[4] for w in lab).strip(),
            text=" ".join(w[4] for w in g).strip(),
            amount=to_num(amt) if AMT_RE.match(amt.strip()) else None,
        ))
    return out


def _line_amount(line):
    if line["amount"] is not None:
        return line["amount"]
    match = AMOUNT_TEXT_RE.search(line.get("text", "").replace("\xa0", " "))
    return to_num(match.group(0)) if match else None


def _classify(sub):
    s = sub.lower()
    if s.startswith("services data"):
        return "J"
    if "roaming" in s and ("data" in s or "internet" in s):
        return "L"
    if s.startswith("roaming"):
        return "K"
    return "I"  # national / international communications + SMS


def parse_invoice(path):
    doc = fitz.open(path)
    res = dict(file=path, pages=len(doc), invoice_no=None, total_ht=None, lines={}, warnings=[])
    details = [i for i in range(len(doc)) if DETAIL_MARKER_RE.search(doc[i].get_text())]
    if not details:
        doc.close()
        raise ValueError(f"No 'Vos références' detail section was found in {path}.")
    first_detail = details[0]

    # ---- page 1: invoice number / total HT
    t0 = doc[0].get_text()
    m = re.search(r"\n(20\d{14})\n", t0)
    res["invoice_no"] = m.group(1) if m else None
    m = re.search(r"Total Hors Taxes\n([\d ]+,\d{3})", t0)
    res["total_ht"] = to_num(m.group(1)) if m else None

    # ---- recap pages -> W text
    recap = {}
    for i in range(1, first_detail):
        t = doc[i].get_text()
        if "Récapitulatif" not in t:
            continue
        recap_pattern = re.compile(
            rf"\n([A-Za-zÀ-ÿ@ ]+?)\s*\n([\d ]+,\d{{3}})\n({PHONE_PATTERN})"
        )
        for offer, amt, raw_number in recap_pattern.findall(t):
            number = normalize_tunisian_phone(raw_number)
            recap[number] = f"{raw_number} {offer.strip()} {amt}"

    # ---- summary pages (header blocks) -> G, I, J, K, L + clip rectangles
    blk, top, sub = None, None, None
    phone_pending = 0

    def close_sub():
        if blk is not None and sub is not None:
            val = sum(sub["items"]) if sub["items"] else (sub["amount"] or 0.0)
            blk["sections"].append((sub["name"], round(val, 3)))

    for i in range(1, first_detail):
        page = doc[i]
        if not SUMMARY_HEADER_RE.search(page.get_text()):
            continue
        for ln in _lines(page):
            lab = ln["label"]
            if ln["y0"] < 90 or lab.startswith(("Description", "Nom et Pr")):
                continue
            if lab.startswith("Offre"):
                offer = re.split(r"Nom et Pr", lab.split(":", 1)[-1])[0].strip()
                blk = dict(offer=offer, number=None, G=None, abo=None,
                           cons=0.0, rem=0.0, sections=[], clips=[[i, ln["y0"] - 4, ln["y1"]]])
                top, sub = None, None
                phone_pending = 0
                continue
            if blk is None:
                continue
            if blk["clips"][-1][0] != i:            # block continues on next page
                blk["clips"].append([i, 88, ln["y1"]])
            blk["clips"][-1][2] = ln["y1"]
            if phone_pending:
                found_number = find_tunisian_phone(ln["text"])
                if found_number:
                    blk["number"] = found_number
                    phone_pending = 0
                else:
                    phone_pending -= 1
            if is_phone_label(lab):
                blk["number"] = find_tunisian_phone(ln["text"])
                phone_pending = 0 if blk["number"] else 2
            elif lab.startswith("Abonnements"):
                top, blk["abo"] = "ABO", _line_amount(ln)
            elif lab.startswith("Consommations"):
                top, blk["cons"] = "CONS", _line_amount(ln) or 0.0
            elif lab.startswith("Remises"):
                close_sub(); sub = None
                top, blk["rem"] = "REM", _line_amount(ln) or 0.0
            elif lab.startswith("Montant Total"):
                phone_pending = 0
                close_sub(); sub = None
                blk["G"] = _line_amount(ln)
                c = {"I": 0.0, "J": 0.0, "K": 0.0, "L": 0.0}
                for name, v in blk["sections"]:
                    c[_classify(name)] += v
                blk.update({k: round(v, 3) for k, v in c.items()})
                if abs(sum(c.values()) - blk["cons"]) > 0.002:
                    res["warnings"].append(f"{blk['number']}: I+J+K+L={sum(c.values()):.3f} ≠ Consommations {blk['cons']:.3f}")
                if blk["G"] is not None and abs((blk["abo"] or 0) + blk["cons"] + blk["rem"] - blk["G"]) > 0.002:
                    res["warnings"].append(f"{blk['number']}: Abonnements+Consommations+Remises ≠ Total {blk['G']}")
                res["lines"].setdefault(blk["number"], {}).update(
                    offer=blk["offer"], G=blk["G"], abonnements=blk["abo"], consommations=blk["cons"],
                    remises=blk["rem"], I=blk["I"], J=blk["J"], K=blk["K"], L=blk["L"],
                    sections=blk["sections"], header_clips=[tuple(c) for c in blk["clips"]])
                blk = None
            elif top == "CONS":
                if ln["x0"] < 66:                    # sub-section heading
                    close_sub()
                    sub = dict(name=lab, amount=_line_amount(ln), items=[])
                elif sub is not None and _line_amount(ln) is not None:
                    sub["items"].append(_line_amount(ln))

    # ---- detail pages -> E, F, H, U, V
    det, num = {}, None
    for i in range(first_detail, len(doc)):
        t = doc[i].get_text()
        found_number = find_detail_phone(t)
        if found_number:
            num = found_number
        if num is None:
            continue
        pg = i + 1      # continuation pages without a header belong to the current line
        d = det.setdefault(num, dict(E=pg, F=pg, im_start=None, im_end=None,
                                     as_start=None, as_end=None, H=0.0, _sec=None,
                                     required_detail_pages=set()))
        d["F"] = pg
        if is_voice_sms_detail_page(t):
            d["required_detail_pages"].add(pg)
        L_ = [x.strip() for x in t.split("\n")]
        for k, l in enumerate(L_):
            if l == "Internet Mobile":
                d["_sec"] = "IM"; d["im_start"] = d["im_start"] or pg
            elif l == "Autres Services":
                d["_sec"] = "AS"; d["as_start"] = d["as_start"] or pg
            elif l == "Total" and d["_sec"] == "IM":
                d["im_end"] = pg; d["H"] = round((to_num(L_[k + 1]) or 0) / 1000, 3); d["_sec"] = None
            elif l == "Total" and d["_sec"] == "AS":
                d["as_end"] = pg; d["_sec"] = None

    def rng(a, b):
        return (a, b) if a and b and b >= a else None

    for num, d in det.items():
        U = rng(d["im_start"] and d["im_start"] + 1, d["im_end"] and d["im_end"] - 1)
        V = rng(d["as_start"] and d["as_start"] + 1, d["as_end"] and d["as_end"] - 1)
        res["lines"].setdefault(num, {}).update(
            E=d["E"], F=d["F"], H=d["H"], U=U, V=V,
            required_detail_pages=tuple(sorted(d["required_detail_pages"])),
        )
    for num, rec in res["lines"].items():
        rec["W"] = recap.get(num)
    s = sum(r.get("G") or 0 for r in res["lines"].values())
    res["sum_lines"] = round(s, 3)
    if res["total_ht"] and abs(s - res["total_ht"]) > 0.01:
        res["warnings"].append(f"Sum of line totals {s:.3f} ≠ invoice Total HT {res['total_ht']:.3f}")
    doc.close()
    return res
