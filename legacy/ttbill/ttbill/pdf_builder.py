"""Build the per-user bill PDF: page 1 = summary header block, then detail pages
without the 'Internet Mobile' (U) and 'Autres Services' (V) page ranges."""
import fitz


def kept_pages(rec):
    drop = set()
    for r in (rec.get("U"), rec.get("V")):
        if r:
            drop.update(range(r[0], r[1] + 1))
    return [p for p in range(rec["E"], rec["F"] + 1) if p not in drop]


def build_user_pdf(src, rec, out_path):
    """src: open fitz.Document of the big invoice; rec: parsed line record."""
    out = fitz.open()
    W, H = fitz.paper_size("a4")
    page = out.new_page(width=W, height=H)
    y = 30
    for pno, y0, y1 in rec["header_clips"]:
        sp = src[pno]
        clip = fitz.Rect(40, max(0, y0 - 2), sp.rect.width - 40, y1 + 6)
        target = fitz.Rect(clip.x0, y, clip.x1, y + clip.height)
        page.show_pdf_page(target, src, pno, clip=clip)
        y += clip.height + 4
    for p in kept_pages(rec):
        out.insert_pdf(src, from_page=p - 1, to_page=p - 1)
    out.save(out_path, garbage=3, deflate=True)
    out.close()
    return out_path
