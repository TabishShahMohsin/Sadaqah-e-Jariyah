#!/usr/bin/env python3
"""
Page fingerprints of every archive file, blind to metadata: the same PDF saved again by WhatsApp, Classroom, Drive or a
phone app (new title, author, dates, IDs, incremental saves) gets the same fingerprints; so does a recompressed image.

    python3 tools/pagehash.py                 adds what's missing (safe to stop and run again)
    python3 tools/pagehash.py --budget 600    stop after ~10 minutes
    python3 tools/pagehash.py --prefix Faculty-of-Science/BCA

Per page, four fingerprints, any of which may be empty:
  c  what the page draws: its content stream(s) and the raw data of the images on it. Metadata, document structure
     and object numbering don't enter it. Same c = the same page, byte for byte in what is drawn.
  t  its text, lower-cased with everything but letters and digits removed (≥ 60 characters, else empty): survives
     re-exports and 'print to PDF'.
  v  a picture signature of the rendered page, for pages without text (scans, photos, drawings): a difference hash
     on a 48×64 grey grid that keeps only the clear light/dark steps (a mask says which), zlib + base64. Survives
     recompression, resizing and small shifts; a new photo of the same paper is a different picture. Blank pages: none.
  i  the raw data of the images on the page only (no drawing instructions): a scan reused inside a compilation.
Images (jpg/png) are one page with v only.

Stored in .sej-cache/pagehash.jsonl.gz (local only; it is rebuilt from the files), one line per file content:
{"h": sha256 of the file, "v": 2, "n": pages, "pg": ["c|t|v|i", …]}. tools/dupes.py and the sorter use it.
"""
import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

CACHE = os.path.join(REPO, ".sej-cache", "pagehash.jsonl.gz")
KINDS = ("pdf", "jpg", "jpeg", "png")
MAX_PAGES = 400        # pages fingerprinted per file
VIS_PAGES = 150        # pages rendered for picture hashes (only pages without text need them)
MIN_TEXT = 60
VERSION = 2
VW, VH, VTHR = 48, 64, 6      # picture grid and the smallest grey step that counts
V_SAME = 0.08                 # share of clear steps allowed to differ for "the same picture"
V_MIN_BITS = 120              # fewer clear steps than this: too empty to judge


def h8(b):
    return hashlib.blake2b(b, digest_size=8).hexdigest()


def norm_text(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def vsig(im):
    """The picture signature (see above) as text; '' for a blank or near-empty page."""
    from PIL import Image, ImageOps
    g = ImageOps.autocontrast(im.convert("L"), cutoff=1).resize((VW + 1, VH), Image.LANCZOS)
    px = g.tobytes()
    val = mask = 0
    for r in range(VH):
        row = px[r * (VW + 1):(r + 1) * (VW + 1)]
        for c in range(VW):
            d = row[c] - row[c + 1]
            val = (val << 1) | (d > 0)
            mask = (mask << 1) | (abs(d) >= VTHR)
    if bin(mask).count("1") < V_MIN_BITS:
        return ""
    n = VW * VH // 8
    return base64.b64encode(zlib.compress((val & mask).to_bytes(n, "big") + mask.to_bytes(n, "big"), 9)).decode()


def vbits(s):
    """(value, mask) integers of a signature."""
    raw = zlib.decompress(base64.b64decode(s))
    n = len(raw) // 2
    return int.from_bytes(raw[:n], "big"), int.from_bytes(raw[n:], "big")


def vdist(a, b):
    """Share of the clear steps both pictures have that point the other way (0 = same picture); None if too few."""
    common = a[1] & b[1]
    n = bin(common).count("1")
    if n < V_MIN_BITS:                                       # near-empty pages (title slides) prove nothing
        return None
    return bin((a[0] ^ b[0]) & common).count("1") / n


def _xobject_data(res, h, depth=0, images=None, seen=None):
    """Feed the raw data of every image/form on a page (sorted by name) into h; each object once (LibreOffice repeats
    the whole list inside every form, which would otherwise multiply)."""
    seen = set() if seen is None else seen
    if not res or depth > 3:
        return
    try:
        xo = res.get_object().get("/XObject")
    except Exception:  # noqa: BLE001
        return
    if not xo:
        return
    xo = xo.get_object()
    for name in sorted(xo.keys()):
        try:
            ref = xo.raw_get(name)
            key = (getattr(ref, "idnum", None), getattr(ref, "generation", None)) if hasattr(ref, "idnum") else id(ref)
            if key in seen:
                continue
            seen.add(key)
            obj = xo[name].get_object()
            d = hashlib.sha1(obj._data or b"").digest()      # raw (still compressed) stream bytes: no decoding
            h.update(d)
            if obj.get("/Subtype") == "/Form":
                _xobject_data(obj.get("/Resources"), h, depth + 1, images, seen)
            elif images is not None and obj.get("/Subtype") == "/Image" and len(obj._data or b"") > 2000:
                images.append(d)
        except Exception:  # noqa: BLE001
            continue


def pdf_pages(path):
    """(page count, [(c, i) per page]) from the PDF's drawing instructions; (0, []) if it can't be read."""
    import logging
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)      # damaged-but-readable files are common; no noise
    try:
        r = PdfReader(path, strict=False)
        n = len(r.pages)
    except Exception:  # noqa: BLE001
        return 0, []
    out = []
    for page in r.pages[:MAX_PAGES]:
        try:
            h = hashlib.blake2b(digest_size=8)
            data = page.get_contents()
            body = data.get_data() if data is not None else b""
            h.update(body)
            imgs = []
            _xobject_data(page.get("/Resources"), h, images=imgs)
            i = h8(b"".join(sorted(imgs))) if imgs else ""
            out.append((h.hexdigest() if (body.strip() or page.get("/Resources")) else "", i))
        except Exception:  # noqa: BLE001
            out.append(("", ""))
    return n, out


def strict_pages(path):
    """Per page, a hash of everything that can change how it looks: the drawing (c), the embedded fonts, page size,
    crop and rotation, and the visible annotations (highlights, ink, comments; not invisible links). Two files with
    equal strict pages differ only in metadata / wrapping. None if it can't be read."""
    import logging
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        r = PdfReader(path, strict=False)
        out = []
        for page in r.pages[:MAX_PAGES]:
            h = hashlib.blake2b(digest_size=12)
            data = page.get_contents()
            h.update(data.get_data() if data is not None else b"")
            _xobject_data(page.get("/Resources"), h)
            for k in ("/MediaBox", "/CropBox", "/Rotate"):
                v = page.get(k)
                h.update(f"{k}={[round(float(x), 1) for x in v] if isinstance(v, list) else v}".encode())
            res = page.get("/Resources")
            fonts = res.get_object().get("/Font") if res else None
            for name in sorted(fonts.get_object().keys()) if fonts else []:
                fo = fonts.get_object()[name].get_object()
                h.update(f"{name}:{fo.get('/BaseFont')}:{fo.get('/Subtype')}".encode())
                fd = fo.get("/FontDescriptor")
                for ff in ("/FontFile", "/FontFile2", "/FontFile3"):
                    if fd and ff in fd.get_object():
                        h.update(hashlib.sha1(fd.get_object()[ff].get_object()._data or b"").digest())
            for a in page.get("/Annots") or []:
                a = a.get_object()
                if a.get("/Subtype") in ("/Link", "/Popup"):
                    continue
                h.update(f"{a.get('/Subtype')}|{[round(float(x)) for x in (a.get('/Rect') or [])]}|{a.get('/Contents')}|"
                         f"{a.get('/C')}|{a.get('/QuadPoints')}".encode())
                ap = (a.get("/AP") or {}).get("/N")
                if ap is not None:
                    try:
                        h.update(hashlib.sha1(ap.get_object()._data or b"").digest())
                    except Exception:  # noqa: BLE001
                        h.update(b"ap?")
            out.append(h.hexdigest())
        return out
    except Exception:  # noqa: BLE001
        return None


def pdf_texts(path, n):
    try:
        out = subprocess.run(["pdftotext", "-l", str(min(n, MAX_PAGES)), path, "-"], capture_output=True, text=True,
                             errors="ignore", timeout=FILE_LIMIT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    pages = out.split("\f")
    return [h8(t.encode()) if len(t) >= MIN_TEXT else "" for t in (norm_text(p) for p in pages[:min(n, MAX_PAGES)])]


def pdf_visual(path, pages):
    """Picture hashes for the given (1-based) pages, rendered small in one pdftoppm call."""
    from PIL import Image
    if not pages:
        return {}
    first, last = min(pages), max(pages)
    out = {}
    with tempfile.TemporaryDirectory() as td:
        try:
            subprocess.run(["pdftoppm", "-f", str(first), "-l", str(last), "-scale-to", "160", "-gray", "-png", path,
                            os.path.join(td, "p")], capture_output=True, timeout=FILE_LIMIT)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        for f in os.listdir(td):
            m = re.search(r"-(\d+)\.png$", f)
            if m and int(m.group(1)) in pages:
                try:
                    with Image.open(os.path.join(td, f)) as im:
                        out[int(m.group(1))] = vsig(im)
                except Exception:  # noqa: BLE001
                    pass
    return out


def fingerprint(path, ext=None):
    """{"v": 2, "n": pages, "pg": ["c|t|v|i", …]} for one file, or None."""
    ext = (ext or path.rsplit(".", 1)[-1]).lower()
    if ext in ("jpg", "jpeg", "png"):
        from PIL import Image, ImageOps
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                return {"v": VERSION, "n": 1, "pg": [f"||{vsig(im)}|"]}
        except Exception:  # noqa: BLE001
            return None
    if ext != "pdf":
        return None
    n, cs = pdf_pages(path)
    if not n:
        return None
    m = min(n, MAX_PAGES)
    cs = (cs + [("", "")] * m)[:m]
    ts = (pdf_texts(path, n) + [""] * m)[:m]
    need = [i + 1 for i in range(min(m, VIS_PAGES)) if not ts[i]]
    vs = pdf_visual(path, need)
    return {"v": VERSION, "n": n, "pg": [f"{cs[i][0]}|{ts[i]}|{vs.get(i + 1, '')}|{cs[i][1]}" for i in range(m)]}


def load_cache():
    out = {}
    if os.path.exists(CACHE):
        try:
            with gzip.open(CACHE, "rt", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        try:
                            r = json.loads(line)
                            if r.get("v") == VERSION:          # older fingerprints are made again
                                out[r["h"]] = r
                        except ValueError:
                            pass        # a line cut off by an interrupted save
        except (OSError, EOFError):
            pass
    return out


def append(records):
    if not records:
        return
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with gzip.open(CACHE, "at", encoding="utf-8") as fh:     # one gzip member per save; readers see them as one stream
        for r in records:
            fh.write(json.dumps(r, separators=(",", ":")) + "\n")


FILE_LIMIT = 90               # seconds per file: a damaged PDF can make a reader loop forever


class _Slow(Exception):
    pass


def _alarm(*_):
    raise _Slow()


def _one(args):
    path, h = args
    import signal
    old = signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(FILE_LIMIT)
    try:
        r = fingerprint(path)
    except _Slow:
        r = {"v": VERSION, "n": 0, "pg": [], "err": "too slow to read"}
    except Exception:  # noqa: BLE001
        r = None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    return h, r


def todo(state=None, prefix=""):
    import sej
    state = state or sej.load_state()
    have = load_cache()
    seen, out = set(have), []
    for p, e in sorted(state.items()):
        h = e.get("h")
        if not h or h in seen or e.get("link") or not p.startswith(prefix) or p.rsplit(".", 1)[-1].lower() not in KINDS:
            continue
        lp = os.path.join(REPO, p)
        if os.path.exists(lp):
            seen.add(h)
            out.append((lp, h, e.get("s") or 0))
    out.sort(key=lambda x: x[2])                              # small files first: most of the archive is done soonest
    return out, have


def run(budget=0, jobs=None, prefix="", log=print):
    work, have = todo(prefix=prefix)
    total_bytes = sum(x[2] for x in work)
    log(f"{len(have)} fingerprinted, {len(work)} to go ({total_bytes / 1e9:.1f} GB)")
    t0, done, buf, saved = time.time(), 0, [], time.time()
    jobs = jobs or max(1, (os.cpu_count() or 2) - 1)
    with ProcessPoolExecutor(jobs) as pool:
        it = iter(work)
        futs = {}
        for lp, h, _ in it:
            futs[pool.submit(_one, (lp, h))] = h
            if len(futs) >= jobs * 2:
                break
        while futs:
            fin, _ = wait(futs, return_when=FIRST_COMPLETED)
            for f in fin:
                futs.pop(f)
                h, r = f.result()
                buf.append({"h": h, **(r or {"v": VERSION, "n": 0, "pg": []})})   # unreadable files are remembered too
                done += 1
                if len(buf) >= 100 or time.time() - saved > 15:      # saved often: an interrupted run loses little
                    append(buf)
                    buf, saved = [], time.time()
                    log(f"  {done}/{len(work)} files ({time.time() - t0:.0f}s)")
                if not (budget and time.time() - t0 > budget):
                    nxt = next(it, None)
                    if nxt:
                        futs[pool.submit(_one, (nxt[0], nxt[1]))] = nxt[1]
    append(buf)
    left = len(work) - done
    log(f"fingerprinted {done} files in {time.time() - t0:.0f}s; {left} left" + (" (run again to continue)" if left else ""))
    return left


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--budget", type=float, default=0, help="seconds before stopping (0 = until done)")
    ap.add_argument("--jobs", type=int, default=0)
    ap.add_argument("--prefix", default="")
    a = ap.parse_args()
    run(a.budget, a.jobs or None, a.prefix)


if __name__ == "__main__":
    main()
