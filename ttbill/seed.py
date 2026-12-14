"""One-time import: lines from an existing 'Factures TT Mobile' sheet + Per Number/email from RDGN-Tunis."""
import re, unicodedata, difflib, openpyxl


def _toks(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().upper()
    s = re.sub(r"\(1ER DOC\)", "", s).replace("'", "")
    return [t for t in re.split(r"[^A-Z]+", s) if t]


def load_directory(rdgn_path):
    wb = openpyxl.load_workbook(rdgn_path, read_only=True, data_only=True)
    out = []
    for sheet, name_col, mail_col in [("RDGN", 3, 5), ("STAFF", 5, 6)]:
        for r in wb[sheet].iter_rows(min_row=2, values_only=True):
            if r[0] and r[name_col] and _toks(r[name_col]):
                out.append(dict(per=str(r[0]).strip(), toks=_toks(r[name_col]), name=str(r[name_col]).strip(),
                                email=(str(r[mail_col]).strip() if r[mail_col] and "@" in str(r[mail_col]) else None)))
    return out


def match(name, directory):
    t = _toks(name); S = set(t)
    for d in directory:
        if set(d["toks"]) == S or sorted("".join(d["toks"])) == sorted("".join(t)):
            return d, "exact"
    for d in directory:
        if S <= set(d["toks"]) or (set(d["toks"]) <= S and len(d["toks"]) >= 2):
            return d, "partial"
    best = max(directory, key=lambda d: difflib.SequenceMatcher(None, " ".join(sorted(t)), " ".join(sorted(d["toks"]))).ratio())
    r = difflib.SequenceMatcher(None, " ".join(sorted(t)), " ".join(sorted(best["toks"]))).ratio()
    return (best, f"fuzzy {r:.2f}") if r >= 0.85 else (None, "none")


def seed(con, factures_path, sheet, rdgn_path):
    directory = load_directory(rdgn_path)
    ws = openpyxl.load_workbook(factures_path, data_only=True)[sheet]
    report = []
    for r in range(3, ws.max_row + 1):
        phone, plan, staff = ws.cell(r, 2).value, ws.cell(r, 3).value, ws.cell(r, 4).value
        if not phone or not staff:
            continue
        disp = re.sub(r"\s+", " ", str(staff).replace("\xa0", " ")).strip()
        d, how = match(disp, directory)
        if d and not d["email"]:   # prefer an entry with an email for the same Per Number
            d = next((x for x in directory if x["per"] == d["per"] and x["email"]), d)
        per = d["per"] if d else f"UNK-{phone}"
        nom = ws.cell(r, 29).value            # 'Nom Facture' e.g. '202601 - ISMAIL'
        label = re.split(r"\s*-\s*", str(nom), maxsplit=1)[-1].strip() if nom else None
        con.execute("INSERT INTO staff(per_number,name,email) VALUES(?,?,?) ON CONFLICT(per_number) DO NOTHING",
                    (per, re.sub(r"\s*\(1er doc\)", "", disp), d["email"] if d else None))
        con.execute("""INSERT INTO lines(phone,plan,per_number,display_name,file_tag,file_label) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(phone) DO UPDATE SET plan=excluded.plan,per_number=excluded.per_number,
                    display_name=excluded.display_name,file_tag=excluded.file_tag,file_label=excluded.file_label""",
                    (str(phone), plan, per, disp, "1er doc" if "1er doc" in disp else "main", label))
        report.append((str(phone), disp, per, how, d["name"] if d else None, d["email"] if d else None))
    con.commit()
    return report


if __name__ == "__main__":
    import sys
    from . import db
    for row in seed(db.connect(), sys.argv[1], sys.argv[2], sys.argv[3]):
        print(row)
