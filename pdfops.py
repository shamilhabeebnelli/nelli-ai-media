"""Free PDF toolkit built on PyMuPDF (AGPL, no external binaries, no paid API).

Every operation takes input file paths and returns (bytes, filename, mime).
Kept deliberately small so it fits the free Render instance (512 MB).
"""
import io, os, re, zipfile

import pymupdf

MAX_PAGES_RENDER = 40
RENDER_DPI = 150


class PdfError(Exception):
    pass


def parse_pages(spec, total):
    """'1-3,5' -> [0,1,2,4] (0-based). Empty spec means every page."""
    spec = (spec or "").strip()
    if not spec:
        return list(range(total))
    out = []
    for part in re.split(r"[,\s]+", spec):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            out.extend(range(a - 1, b))
        elif part.isdigit():
            out.append(int(part) - 1)
        else:
            raise PdfError("I could not read the page numbers. Use 1-3 or 1,3,5.")
    pages = [p for p in out if 0 <= p < total]
    if not pages:
        raise PdfError("Those page numbers are outside the document, which has %d pages." % total)
    return sorted(set(pages))


def _open(path, password=None):
    doc = pymupdf.open(path)
    if doc.needs_pass:
        if not password or not doc.authenticate(password):
            raise PdfError("That PDF is locked. Send the password with the request, like: unlock 1234")
    return doc


def _save(doc, **kw):
    buf = io.BytesIO()
    doc.save(buf, **kw)
    return buf.getvalue()



MAL_FONTS = ["/app/fonts/NotoSansMalayalam-Regular.ttf",
             "/usr/share/fonts/truetype/noto/NotoSansMalayalam-Regular.ttf"]


def _mal_font():
    for f in MAL_FONTS:
        if os.path.exists(f):
            return f
    return None


MAL_FONT = None


def _has_malayalam(text):
    return any(0x0D00 <= ord(c) <= 0x0D7F for c in str(text or ""))


def _insert(page, point, text, size, color):
    """Insert text; use a Malayalam font when the text needs one."""
    if _has_malayalam(text):
        font = _mal_font()
        if not font:
            raise PdfError("I cannot write Malayalam text on a PDF here yet. English and numbers work.")
        page.insert_text(point, text, fontsize=size, color=color, fontname="Mal", fontfile=font)
    else:
        page.insert_text(point, text, fontsize=size, color=color, fontname="helv")


def op_merge(paths, params=None):
    if len(paths) < 2:
        raise PdfError("Merging needs at least two PDFs. Send them both, then say merge.")
    out = pymupdf.open()
    for p in paths:
        src = _open(p)
        out.insert_pdf(src)
        src.close()
    if out.page_count == 0:
        raise PdfError("Those files had no pages to merge.")
    return _save(out, garbage=3, deflate=True), "merged.pdf", "application/pdf"


def op_extract(paths, params):
    doc = _open(paths[0], params.get("password"))
    pages = parse_pages(params.get("pages"), doc.page_count)
    out = pymupdf.open()
    for i in pages:
        out.insert_pdf(doc, from_page=i, to_page=i)
    return _save(out, garbage=3, deflate=True), "pages.pdf", "application/pdf"


def op_remove(paths, params):
    doc = _open(paths[0], params.get("password"))
    drop = set(parse_pages(params.get("pages"), doc.page_count))
    keep = [i for i in range(doc.page_count) if i not in drop]
    if not keep:
        raise PdfError("That would remove every page. Give me fewer pages to remove.")
    out = pymupdf.open()
    for i in keep:
        out.insert_pdf(doc, from_page=i, to_page=i)
    return _save(out, garbage=3, deflate=True), "trimmed.pdf", "application/pdf"


def op_rotate(paths, params):
    doc = _open(paths[0], params.get("password"))
    deg = int(params.get("deg") or 90)
    if deg % 90 != 0:
        raise PdfError("Rotation has to be 90, 180 or 270.")
    pages = parse_pages(params.get("pages"), doc.page_count) if params.get("pages") else range(doc.page_count)
    for i in pages:
        page = doc[i]
        page.set_rotation((page.rotation + deg) % 360)
    return _save(doc, garbage=3, deflate=True), "rotated.pdf", "application/pdf"


def op_compress(paths, params):
    doc = _open(paths[0], params.get("password"))
    data = _save(doc, garbage=4, deflate=True, clean=True, deflate_images=True, deflate_fonts=True)
    return data, "compressed.pdf", "application/pdf"


def op_tojpg(paths, params):
    doc = _open(paths[0], params.get("password"))
    dpi = int(params.get("dpi") or RENDER_DPI)
    quality = int(params.get("quality") or 80)
    if params.get("pages"):
        idxs = parse_pages(params.get("pages"), doc.page_count)[:MAX_PAGES_RENDER]
    else:
        idxs = list(range(min(doc.page_count, MAX_PAGES_RENDER)))
    if len(idxs) == 1:
        pix = doc[idxs[0]].get_pixmap(dpi=dpi)
        return pix.tobytes("jpg", jpg_quality=quality), "page-%d.jpg" % (idxs[0] + 1), "image/jpeg"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in idxs:
            pix = doc[i].get_pixmap(dpi=dpi)
            z.writestr("page-%02d.jpg" % (i + 1), pix.tobytes("jpg", jpg_quality=quality))
    return buf.getvalue(), "pages.zip", "application/zip"


def op_protect(paths, params):
    pw = str(params.get("password") or "").strip()
    if len(pw) < 4:
        raise PdfError("Give me a password of at least 4 characters, like: protect 4821")
    doc = _open(paths[0], params.get("password"))
    data = _save(doc, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw=pw + "-owner", user_pw=pw, garbage=3, deflate=True)
    return data, "protected.pdf", "application/pdf"


def op_unlock(paths, params):
    pw = str(params.get("password") or "").strip()
    doc = pymupdf.open(paths[0])
    if doc.needs_pass and (not pw or not doc.authenticate(pw)):
        raise PdfError("That password did not open the PDF. Send it like: unlock 1234")
    data = _save(doc, encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=3, deflate=True)
    return data, "unlocked.pdf", "application/pdf"


def op_watermark(paths, params):
    text = str(params.get("text") or "").strip() or "CONFIDENTIAL"
    doc = _open(paths[0], params.get("password"))
    label = text[:60]
    for page in doc:
        rect = page.rect
        size = max(18, min(rect.width, rect.height) / 12)
        width = pymupdf.get_text_length(label, fontname="helv", fontsize=size)
        cx, cy = rect.width / 2.0, rect.height / 2.0
        half = width / 2.0
        origin = pymupdf.Point(cx - half * 0.7071, cy + half * 0.7071)
        page.insert_text(
            origin,
            label,
            fontsize=size,
            color=(0.6, 0.6, 0.6),
            overlay=True,
            morph=(origin, pymupdf.Matrix(45)),
        )
    return _save(doc, garbage=3, deflate=True), "watermarked.pdf", "application/pdf"


def _span_for(page, rect):
    d = page.get_text("dict")
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            for sp in l.get("spans", []):
                if not (sp.get("text") or "").strip():
                    continue
                r = pymupdf.Rect(sp["bbox"])
                if r.intersects(rect):
                    return sp
    return None


def op_edit(paths, params):
    """Replace existing words, keeping position and rough size/colour."""
    find = str(params.get("find") or "").strip()
    repl = str(params.get("replace") or "")
    if not find:
        raise PdfError('Tell me what to change, like: replace "old text" with "new text"')
    doc = _open(paths[0], params.get("password"))
    pages = parse_pages(params.get("pages"), doc.page_count) if params.get("pages") else list(range(doc.page_count))
    hits = 0
    for i in pages:
        page = doc[i]
        rects = page.search_for(find)
        if not rects:
            continue
        targets = []
        for r in rects:
            targets.append((r, _span_for(page, r)))
            try:
                page.add_redact_annot(r, fill=False)
            except TypeError:
                page.add_redact_annot(r)
        try:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
        except Exception:
            page.apply_redactions()
        for r, sp in targets:
            size = float(sp["size"]) if sp and sp.get("size") else max(6.0, r.height * 0.75)
            col = (0, 0, 0)
            if sp and isinstance(sp.get("color"), int):
                try:
                    col = pymupdf.sRGB_to_pdf(sp["color"])
                except Exception:
                    col = (0, 0, 0)
            origin = pymupdf.Point(r.x0, r.y1 - size * 0.22)
            _insert(page, origin, repl, size, col)
            hits += 1
    if not hits:
        raise PdfError("I could not find that text in the PDF, so I changed nothing.")
    return _save(doc, garbage=3, deflate=True), "edited.pdf", "application/pdf"


def op_addtext(paths, params):
    """Add new text on a page at a chosen spot."""
    text = str(params.get("text") or "").strip()
    if not text:
        raise PdfError("Tell me what text to add.")
    doc = _open(paths[0], params.get("password"))
    idx = int(params.get("page") or 1) - 1
    if idx < 0 or idx >= doc.page_count:
        raise PdfError("That page does not exist in this PDF.")
    page = doc[idx]
    size = float(params.get("size") or 12)
    rect = page.rect
    x = float(params.get("x") if params.get("x") is not None else 40)
    y = float(params.get("y") if params.get("y") is not None else rect.height - 40)
    _insert(page, pymupdf.Point(x, y), text[:400], size, (0, 0, 0))
    return _save(doc, garbage=3, deflate=True), "text-added.pdf", "application/pdf"


OPS = {
    "merge": op_merge,
    "extract": op_extract,
    "remove": op_remove,
    "rotate": op_rotate,
    "compress": op_compress,
    "tojpg": op_tojpg,
    "protect": op_protect,
    "unlock": op_unlock,
    "watermark": op_watermark,
    "edit": op_edit,
    "addtext": op_addtext,
}


def run_op(op, paths, params):
    fn = OPS.get(op)
    if not fn:
        raise PdfError("I do not know that PDF operation.")
    return fn(paths, params or {})


# ---------------------------------------------------------------- OCR -------

import shutil
import subprocess
import tempfile

OCR_MAX_PAGES = 40
OCR_DPI = 300
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif")
_LANG_CACHE = {"checked": False, "have": set()}


def tess_langs():
    """Which languages the installed tesseract actually has."""
    if _LANG_CACHE["checked"]:
        return _LANG_CACHE["have"]
    have = set()
    try:
        out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30)
        for line in (out.stdout + out.stderr).splitlines():
            line = line.strip()
            if line and " " not in line and line != "osd":
                have.add(line)
    except Exception:
        have = set()
    _LANG_CACHE["have"] = have
    _LANG_CACHE["checked"] = True
    return have


def pick_lang(want):
    """Map a request to the best installed pair. Returns (tess_lang, note)."""
    have = tess_langs()
    want = (want or "auto").lower()
    if not have:
        raise PdfError("The OCR engine is not installed on this service.")
    def ok(l):
        return l in have
    if want in ("ml", "mal", "malayalam"):
        return ("mal" if ok("mal") else "eng"), ("" if ok("mal") else "Malayalam is not installed here, so I read it as English.")
    if want in ("en", "eng", "english"):
        return ("eng", "")
    if ok("eng") and ok("mal"):
        return ("eng+mal", "")
    if ok("mal"):
        return ("mal", "")
    return ("eng", "Malayalam is not installed here, so I read it as English.")


def _tess_file(path, lang):
    try:
        r = subprocess.run(["tesseract", path, "stdout", "-l", lang, "--psm", "3"],
                           capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise PdfError("OCR took too long on this file. Try fewer pages.")
    if r.returncode != 0 and not r.stdout.strip():
        raise PdfError("The OCR engine failed on this page.")
    return r.stdout or ""


def _tess_png(png_bytes, lang):
    fd, tmp = tempfile.mkstemp(suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(png_bytes)
        return _tess_file(tmp, lang)
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def ocr_text(paths, lang="auto", max_pages=OCR_MAX_PAGES, dpi=OCR_DPI):
    """Return (text, meta). Native text is used where a PDF already has it."""
    tess_lang, note = pick_lang(lang)
    blocks = []
    pages_done = 0
    ocr_pages = 0
    total_pages = 0
    truncated = False
    for path in paths:
        low = path.lower()
        if low.endswith(IMAGE_EXT):
            total_pages += 1
            if pages_done >= max_pages:
                truncated = True
                break
            t = _tess_file(path, tess_lang).strip()
            pages_done += 1
            ocr_pages += 1
            blocks.append(t)
            continue
        doc = pymupdf.open(path)
        if doc.needs_pass:
            raise PdfError("That PDF is locked. Unlock it first, then I can read it.")
        total_pages += doc.page_count
        for i in range(doc.page_count):
            if pages_done >= max_pages:
                truncated = True
                break
            page = doc[i]
            native = (page.get_text() or "").strip()
            if len(native) >= 40:
                blocks.append(native)
            else:
                pix = page.get_pixmap(dpi=dpi)
                blocks.append(_tess_png(pix.tobytes("png"), tess_lang).strip())
                ocr_pages += 1
            pages_done += 1
        if truncated:
            break
    text = "\n\n".join(b for b in blocks if b).strip()
    meta = {"pages": pages_done, "ocr_pages": ocr_pages, "lang": tess_lang,
            "note": note, "truncated": truncated, "chars": len(text)}
    return text, meta
