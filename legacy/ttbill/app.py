"""Streamlit app:  streamlit run app.py"""
import os, tempfile, datetime as dt
import pandas as pd
import streamlit as st
from ttbill import db
from ttbill.pipeline import process_month, recompute, export_deductions
from ttbill.mailer import make_eml, body_for

st.set_page_config(page_title="TT Mobile Bills", layout="wide")
con = db.connect(os.environ.get("TTBILL_DB", "ttbill.db"))
months = [r[0] for r in con.execute("SELECT DISTINCT month FROM line_bills ORDER BY month DESC")]
page = st.sidebar.radio("Étape", ["1. Utilisateurs", "2. Traiter le mois", "3. Envoyer", "4. Réponses",
                                  "5. Déductions", "6. Historique"])

if page == "1. Utilisateurs":
    st.header("Utilisateurs et lignes")
    df = pd.read_sql("""SELECT l.phone, l.display_name, l.file_label, l.plan, l.file_tag, s.per_number, s.email,
                               s.is_manager, l.active
                        FROM lines l LEFT JOIN staff s ON s.per_number=l.per_number ORDER BY l.rowid""", con)
    df["is_manager"] = df["is_manager"].fillna(0).astype(bool); df["active"] = df["active"].fillna(1).astype(bool)
    ed = st.data_editor(df, num_rows="dynamic", use_container_width=True, key="staff")
    if st.button("Enregistrer"):
        for _, r in ed.iterrows():
            if not r["phone"]:
                continue
            per = r["per_number"] or f"UNK-{r['phone']}"
            con.execute("INSERT INTO staff(per_number,name,email,is_manager) VALUES(?,?,?,?) ON CONFLICT(per_number) "
                        "DO UPDATE SET email=excluded.email,is_manager=excluded.is_manager",
                        (per, r["display_name"], r["email"], int(bool(r["is_manager"]))))
            con.execute("INSERT INTO lines(phone,plan,per_number,display_name,file_tag,file_label,active) VALUES(?,?,?,?,?,?,?) "
                        "ON CONFLICT(phone) DO UPDATE SET plan=excluded.plan,per_number=excluded.per_number,"
                        "display_name=excluded.display_name,file_tag=excluded.file_tag,file_label=excluded.file_label,"
                        "active=excluded.active",
                        (str(r["phone"]), r["plan"], per, r["display_name"], r["file_tag"], r["file_label"],
                         int(bool(r["active"]))))
        db.log(con, "edit_staff", "saved"); con.commit(); st.success("Enregistré")

elif page == "2. Traiter le mois":
    st.header("Importer les 2 factures Tunisie Telecom")
    month = st.text_input("Mois facturé (AAAA-MM)",
                          value=(dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m"))
    files = st.file_uploader("Factures PDF (GLOBAL)", type="pdf", accept_multiple_files=True)
    if files and st.button("Lancer le traitement"):
        tmp = tempfile.mkdtemp(); paths = []
        for f in files:
            p = os.path.join(tmp, f.name); open(p, "wb").write(f.getbuffer()); paths.append(p)
        with st.spinner("Analyse des PDF et génération des factures individuelles..."):
            rep = process_month(con, month, paths, f"output/{month}"); recompute(con, month)
        c1, c2, c3 = st.columns(3)
        c1.metric("Lignes traitées", len(rep["found"])); c2.metric("Lignes manquantes", len(rep["missing"]))
        c3.metric("Alertes", len(rep["warnings"]))
        st.dataframe(pd.DataFrame(rep["invoices"]))
        for w in rep["warnings"]:
            st.warning(w)
        if rep["missing"]:
            st.error(f"Non trouvées dans les PDF : {', '.join(rep['missing'])}")

elif page == "3. Envoyer":
    month = st.selectbox("Mois", months)
    rows = db.month_view(con, month) if month else []
    sender = st.text_input("Expéditeur", "rdgn-it@afdb.org")
    df = pd.DataFrame([dict(r) for r in rows])
    if not df.empty:
        st.dataframe(df[["phone", "staff_name", "email", "is_manager", "G", "I", "J", "K", "L", "pdf_path", "sent_at"]],
                     use_container_width=True)
        pick = st.selectbox("Aperçu du message", df["phone"])
        st.text(body_for(next(r for r in rows if r["phone"] == pick), month))
        if st.button("Générer les brouillons Outlook (.eml) et marquer comme envoyés"):
            out = f"output/{month}/emails"; os.makedirs(out, exist_ok=True)
            for r in rows:
                make_eml(r, month, sender, out)
                con.execute("INSERT INTO declarations(line_bill_id,sent_at) VALUES(?,?) ON CONFLICT(line_bill_id) "
                            "DO UPDATE SET sent_at=COALESCE(sent_at,excluded.sent_at)", (r["id"], dt.date.today().isoformat()))
            con.commit(); st.success(f"{len(rows)} brouillons créés dans {out}")

elif page == "4. Réponses":
    month = st.selectbox("Mois", months)
    if month:
        rows = db.month_view(con, month)
        df = pd.DataFrame([dict(id=r["id"], phone=r["phone"], staff=r["staff_name"] or r["display_name"],
                                manager=bool(r["is_manager"]), voix_I=r["I"], roaming_K=r["K"],
                                date_envoi_M=r["sent_at"], date_reponse_N=r["replied_at"],
                                voix_declaree_O=r["declared_voice"]) for r in rows])
        ed = st.data_editor(df, disabled=["id", "phone", "staff", "manager", "voix_I", "roaming_K"],
                            use_container_width=True)
        if st.button("Enregistrer et recalculer"):
            for _, r in ed.iterrows():
                con.execute("INSERT INTO declarations(line_bill_id,sent_at,replied_at,declared_voice) VALUES(?,?,?,?) "
                            "ON CONFLICT(line_bill_id) DO UPDATE SET sent_at=excluded.sent_at,replied_at=excluded.replied_at,"
                            "declared_voice=excluded.declared_voice",
                            (int(r["id"]), r["date_envoi_M"] or None, r["date_reponse_N"] or None,
                             None if pd.isna(r["voix_declaree_O"]) else float(r["voix_declaree_O"])))
            recompute(con, month); db.log(con, "replies", month); st.success("Recalculé")

elif page == "5. Déductions":
    month = st.selectbox("Mois", months)
    if month:
        recompute(con, month)
        df = pd.DataFrame([dict(per=r["per_number"], phone=r["phone"], staff=r["staff_name"], G=r["G"], P=r["P"],
                                regle=r["rule"], alerte=r["warning"]) for r in db.month_view(con, month)])
        st.dataframe(df, use_container_width=True)
        for w in df["alerte"].dropna():
            st.warning(w)
        path = export_deductions(con, month, f"output/{month}/Deductions_{month}.xlsx")
        st.download_button("Télécharger le fichier de déductions", open(path, "rb"), file_name=os.path.basename(path))

else:
    st.header("Historique")
    df = pd.read_sql("""SELECT lb.month, lb.phone, l.display_name, lb.G, lb.H, lb.I, lb.J, lb.K, lb.L,
                               d.declared_voice O, x.amount P
                        FROM line_bills lb JOIN lines l ON l.phone=lb.phone LEFT JOIN declarations d ON d.line_bill_id=lb.id
                        LEFT JOIN deductions x ON x.line_bill_id=lb.id ORDER BY lb.month, l.rowid""", con)
    st.dataframe(df, use_container_width=True)
    if not df.empty:
        st.bar_chart(df.pivot_table(index="month", values=["G", "P"], aggfunc="sum"))
