# TT Mobile Bills – RDGN Tunis

Upload the 2 Tunisie Telecom GLOBAL PDFs -> per-user PDFs, Outlook drafts, amounts database, deductions file.

## Install (Python 3.10+)
    pip install -r requirements.txt

## One-time setup: import users/lines (Per Number + email from RDGN-Tunis)
    python -m ttbill.seed "Factures TT Mobile 2026.xlsx" 09 "RDGN-Tunis.xlsm"
Then in the app (page 1) tick is_manager for managers and complete missing emails.

## Monthly use
    streamlit run app.py        # opens http://localhost:8501
1. Traiter le mois – upload both PDFs: extracts E,F,G,H,I,J,K,L,U,V,W, checks totals, builds one PDF per user
2. Envoyer – preview, generate Outlook drafts (.eml) with the PDF attached
3. Réponses – enter N (reply date) and O (declared voice): the only manual fields
4. Déductions – P computed by rules, export Per Number / Phone / Name / Amount / Bill / CC / 5342
5. Historique – all months stored in ttbill.db (SQLite)

CLI alternative:  python run_month.py 2026-01 fact1.pdf fact2.pdf

## Rules (ttbill/rules.py)
- J (Data Mobile) + L (Roaming Data): always deducted
- I (voice): only what is declared (O); no reply -> 0
- Non-managers: K (roaming voice/SMS) always deducted -> P = J+K+L+O
- Managers: roaming voice free -> P = J+L+O
