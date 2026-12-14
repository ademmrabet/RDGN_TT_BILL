"""Create personal TT bills and a highlighted deduction breakdown format."""
import fitz


NAVY = (0.08, 0.17, 0.29)
TEAL = (0.05, 0.48, 0.49)
PALE_TEAL = (0.90, 0.96, 0.95)
PALE_GOLD = (1.00, 0.96, 0.84)
INK = (0.12, 0.17, 0.23)
MUTED = (0.35, 0.40, 0.46)
# Vertical placement of the original summary block, matched to the supplied
# MALINNE standard bill preview.
STANDARD_SUMMARY_TOP = 171.18


def kept_pages(rec):
    drop = set()
    for page_range in (rec.get("U"), rec.get("V")):
        if page_range:
            drop.update(range(page_range[0], page_range[1] + 1))
    required = set(rec.get("required_detail_pages") or ())
    return [page for page in range(rec["E"], rec["F"] + 1)
            if page not in drop or page in required]


def _draw_breakdown_cover(page, rec, metadata):
    width = page.rect.width
    page.draw_rect(fitz.Rect(0, 0, width, 146), color=None, fill=NAVY)
    page.insert_text((38, 50), "TT MOBILE BILL", fontname="hebo", fontsize=21, color=(1, 1, 1))
    page.insert_text((38, 79), f"Billing period  {metadata['month']}",
                     fontname="helv", fontsize=11, color=(0.83, 0.90, 0.95))
    page.insert_text((38, 105), str(metadata["name"] or "Staff member")[:70],
                     fontname="helv", fontsize=13, color=(1, 1, 1))
    page.insert_text((38, 125), f"Phone  {metadata['phone']}",
                     fontname="helv", fontsize=9, color=(0.83, 0.90, 0.95))

    is_manager = bool(metadata.get("is_manager"))
    I, J, K, L = (float(rec.get(key) or 0.0) for key in "IJKL")
    auto_parts = [("Data Mobile", J)]
    if not is_manager:
        auto_parts.append(("Roaming voice / SMS", K))
    auto_parts.append(("Roaming data", L))
    declare_amount = I + (K if is_manager else 0.0)
    card_top, card_bottom = 181, 354
    gap, margin = 20, 38
    card_width = (width - margin * 2 - gap) / 2
    left = fitz.Rect(margin, card_top, margin + card_width, card_bottom)
    right = fitz.Rect(margin + card_width + gap, card_top, width - margin, card_bottom)
    page.draw_rect(left, color=None, fill=PALE_TEAL)
    page.draw_rect(right, color=None, fill=PALE_GOLD)
    page.insert_text((left.x0 + 17, left.y0 + 29), "AUTOMATIC DEDUCTION",
                     fontname="hebo", fontsize=9, color=TEAL)
    page.insert_text((right.x0 + 17, right.y0 + 29), "VOICE COSTS TO REVIEW",
                     fontname="hebo", fontsize=9, color=(0.56, 0.39, 0.10))
    auto_amount = sum(amount for _, amount in auto_parts)
    page.insert_text((left.x0 + 17, left.y0 + 67), f"{auto_amount:,.3f} DT",
                     fontname="hebo", fontsize=19, color=INK)
    page.insert_text((right.x0 + 17, right.y0 + 67), f"{declare_amount:,.3f} DT",
                     fontname="hebo", fontsize=19, color=INK)
    y = left.y0 + 97
    for label, amount in auto_parts:
        page.insert_text((left.x0 + 17, y), f"{label}: {amount:,.3f} DT",
                         fontname="helv", fontsize=9, color=INK)
        y += 17
    declaration_label = "Voice + roaming voice / SMS" if is_manager else "Voice / SMS"
    page.insert_text((right.x0 + 17, right.y0 + 101), f"{declaration_label}: {declare_amount:,.3f} DT",
                     fontname="helv", fontsize=9, color=INK)
    page.insert_textbox(fitz.Rect(right.x0 + 17, right.y0 + 118, right.x1 - 17, right.y1 - 12),
                        "Declare only the portion of this amount that was for private use.",
                        fontname="helv", fontsize=9, color=MUTED, lineheight=1.2)
    page.insert_text((margin, card_bottom + 35),
                     "The original Tunisie Telecom statement and bill details follow.",
                     fontname="helv", fontsize=10, color=MUTED)


def build_user_pdf(src, rec, out_path, highlight=None):
    """Build a bill PDF; optional metadata adds a clear automatic/private breakdown cover."""
    out = fitz.open()
    if highlight:
        cover = out.new_page(width=595.28, height=841.89)
        _draw_breakdown_cover(cover, rec, highlight)
    width, height = fitz.paper_size("a4")
    page = out.new_page(width=width, height=height)
    y = STANDARD_SUMMARY_TOP
    for page_number, y0, y1 in rec["header_clips"]:
        source_page = src[page_number]
        clip = fitz.Rect(40, max(0, y0 - 2), source_page.rect.width - 40, y1 + 6)
        target = fitz.Rect(clip.x0, y, clip.x1, y + clip.height)
        page.show_pdf_page(target, src, page_number, clip=clip)
        y += clip.height + 4
    for page_number in kept_pages(rec):
        out.insert_pdf(src, from_page=page_number - 1, to_page=page_number - 1)
    out.save(out_path, garbage=3, deflate=True)
    out.close()
    return out_path
