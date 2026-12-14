"""Deduction rules (P).  Agreed policy:
- Data Mobile (J) and Roaming Data (L): always charged, for everyone.
- Voice (I): charged only if the user declares it (O). No reply -> O = 0.
- Non-managers: Roaming voice/SMS (K) always charged.
- Managers: roaming voice/SMS is free (treated like normal calls) -> only declared voice O.
"""


def compute_deduction(bill, replied, declared_voice, is_manager):
    # PostgreSQL NUMERIC values arrive as Decimal, while SQLite and parsed
    # invoices commonly provide floats. Keep arithmetic consistent at this boundary.
    I, J, K, L = (float(bill.get(k) or 0.0) for k in "IJKL")
    O = float(declared_voice or 0.0) if replied else 0.0
    max_voice = I + K if is_manager else I
    warn = None
    if replied and O > max_voice + 0.001:
        warn = f"Declared voice {O:.3f} exceeds billed voice {max_voice:.3f}"
    if is_manager:
        P, rule = J + L + O, "manager: J+L+O"
    else:
        P, rule = J + K + L + O, "staff: J+K+L+O"
    if not replied:
        rule = "no reply (O=0) -> " + rule
    return round(P, 3), rule, warn
