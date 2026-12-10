#!/usr/bin/env python3
"""
Offline test of page fingerprints (tools/pagehash.py) and the duplicate finder/merger (tools/dupes.py) on a small
made-up archive: a PDF saved again with other metadata, an identical copy, a paper inside a compilation, a
recompressed photo, and a different paper with the same layout (must NOT match).
    python3 tools/test_dupes.py
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = 0


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1
    print("  ✓", msg)


def page(text, seed):
    from PIL import Image, ImageDraw
    import random
    rnd = random.Random(seed)
    im = Image.new("RGB", (620, 877), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((40, 30, 580, 80), outline="black")
    d.text((60, 45), "ALIGARH MUSLIM UNIVERSITY  B.TECH EXAMINATION", fill="black")
    for j in range(28):
        d.text((50, 110 + 26 * j), f"{text} " + " ".join(rnd.choice(["deadlock", "paging", "mutex", "frame", "page",
                                                                     "process", "thread", "kernel"]) for _ in range(8)), fill="black")
    return im


def pdf(pages):
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


def resave_with_metadata(data, title):
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    w.add_metadata({"/Title": title, "/Producer": "WhatsApp-ish", "/Author": "Someone"})
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def annotate(data):
    """The same PDF with a highlight-like note added in a reader: same drawing, more on the page."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import FreeText
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    w.add_annotation(page_number=0, annotation=FreeText(text="important!", rect=(50, 550, 200, 600)))
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def main():
    root = tempfile.mkdtemp(prefix="sej-dupes-")
    shutil.copytree(HERE, os.path.join(root, "tools"), ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(root, "catalog", "changes"))
    C = "Faculty-of-Engineering-and-Technology/BTech-and-BE/Computer-Engineering/Sem5/COC3102-AIC3102_Operating-Systems"
    p1, p2, p3 = page("Q1 banker", 1), page("Q2 paging", 2), page("Q3 threads", 3)
    other = page("Q1 scheduling", 99)                                   # same layout, different paper
    paper = pdf([p1, p2])
    photo = io.BytesIO(); p3.save(photo, "JPEG", quality=92)
    photo_wapp = io.BytesIO(); p3.resize((560, 792)).save(photo_wapp, "JPEG", quality=55)   # WhatsApp-style recompression
    files = {
        f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf": (paper, "Ali"),
        f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25_2.pdf": (resave_with_metadata(paper, "Mid sem"), "Bilal"),   # other metadata
        f"{C}/PYQs-and-Assignments/Z_Copy.pdf": (paper, "Chand"),                                       # identical bytes
        f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25_marked.pdf": (annotate(paper), "Junaid"),          # a marked-up copy
        f"{C}/PYQs-and-Assignments/Mid-Sem-Papers_Compiled.pdf": (pdf([page("cover", 7), p1, p2, p3]), "Dev"),  # contains the paper
        f"{C}/PYQs-and-Assignments/Mid-Sem-2_2024-25.pdf": (pdf([other, p2.copy().rotate(180)]), "Esa"),          # different
        f"{C}/Unit-3/Class-Notes_Unit-3.jpg": (photo.getvalue(), "Faiz"),
        f"{C}/Unit-3/Class-Notes_Unit-3_wapp.jpg": (photo_wapp.getvalue(), "Ghazi"),
    }
    rows = []
    for p, (b, credit) in files.items():
        fp = os.path.join(root, p)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        open(fp, "wb").write(b)
        rows.append({"p": p, "s": len(b), "h": hashlib.sha256(b).hexdigest(), "t": 1 + len(rows), "meta": {"credit": credit}})
    with open(os.path.join(root, "catalog", "base.jsonl"), "w") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    os.chdir(root)
    sys.path.insert(0, os.path.join(root, "tools"))
    import pagehash
    import dupes
    import sej

    print("fingerprints")
    a = pagehash.fingerprint(f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf")
    b = pagehash.fingerprint(f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25_2.pdf")
    ok(a["n"] == 2 and a["pg"] == b["pg"], "a PDF saved again with other metadata has the same page fingerprints")
    sig = lambda f: pagehash.vbits(pagehash.fingerprint(f)["pg"][0].split("|")[2])
    x, y = sig(f"{C}/Unit-3/Class-Notes_Unit-3.jpg"), sig(f"{C}/Unit-3/Class-Notes_Unit-3_wapp.jpg")
    o, q1 = sig(f"{C}/PYQs-and-Assignments/Mid-Sem-2_2024-25.pdf"), sig(f"{C}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf")
    dxy, doq = pagehash.vdist(x, y), pagehash.vdist(q1, o)
    ok(dxy <= pagehash.V_SAME, f"a recompressed, resized photo stays the same picture ({dxy:.3f})")
    ok(doq > 2 * pagehash.V_SAME, f"another paper with the same layout is a different picture ({doq:.3f})")
    left = pagehash.run(jobs=2, log=lambda *_: None)
    ok(left == 0 and len(pagehash.load_cache()) == 7, "every distinct file fingerprinted once (7 contents, 8 paths)")

    print("finding")
    rep = dupes.find(log=lambda *_: None)
    gs = rep["groups"]
    paper_g = next(g for g in gs if any(m["p"].endswith("Mid-Sem-1_2024-25.pdf") for m in g["members"]))
    ok({m["p"].rsplit("/", 1)[-1] for m in paper_g["members"]} == {"Mid-Sem-1_2024-25.pdf", "Mid-Sem-1_2024-25_2.pdf", "Z_Copy.pdf"},
       "identical bytes and the re-saved copy form one group")
    ok(paper_g["keep"].endswith("Mid-Sem-1_2024-25.pdf"), "the properly named copy is kept")
    safe_paper = next(g for g in gs if g["safe"] and any(m["p"].endswith("_2.pdf") for m in g["members"]))
    ok(safe_paper["kind"] == "metadata" and {m["p"].rsplit("/", 1)[-1] for m in safe_paper["members"]} ==
       {"Mid-Sem-1_2024-25.pdf", "Mid-Sem-1_2024-25_2.pdf", "Z_Copy.pdf"}, "the clean copies stay safe for Merge all, without the marked one")
    marked = next(g for g in gs if any(m["p"].endswith("_marked.pdf") for m in g["members"]))
    ok(marked is not paper_g and marked["kind"] == "close" and not marked["safe"] if marked is not paper_g else False,
       "a copy with a note added in a reader is never 'metadata only'")
    ok(paper_g["credit"].split(", ")[0] == "Ali" and set(paper_g["credit"].split(", ")) == {"Ali", "Bilal", "Chand"}, "credits combine")
    photo_g = next(g for g in gs if any(m["p"].endswith(".jpg") for m in g["members"]))
    ok(len(photo_g["members"]) == 2 and photo_g["keep"].endswith("Class-Notes_Unit-3.jpg"), "the WhatsApp copy of a photo is found; the better one is kept")
    ok(photo_g["kind"] == "close" and not photo_g["safe"], "a recompressed photo matches by look only: left out of Merge all")
    ok(any(c["small"]["p"].endswith("Mid-Sem-1_2024-25.pdf") or c["small"]["p"].endswith("Z_Copy.pdf") or c["small"]["p"].endswith("_2.pdf")
           for c in rep["contained"]) and any(c["big"]["p"].endswith("Compiled.pdf") for c in rep["contained"]), "the paper is found inside the compilation")
    ok(not any(m["p"].endswith("Mid-Sem-2_2024-25.pdf") for g in gs for m in g["members"]), "a different paper with the same layout isn't a duplicate")

    print("AMU Pedia")
    ped = dict(paper_g, members=[dict(m) for m in paper_g["members"]])
    st0 = sej.load_state()
    ds = [dupes.describe(m["p"], st0, dupes.Index(st0)) for m in photo_g["members"]]
    better = next(d for d in ds if d["p"].endswith("Class-Notes_Unit-3.jpg"))
    st0[better["p"]]["meta"]["credit"] = "AMUPedia"
    ds = [dupes.describe(m["p"], st0, dupes.Index(st0)) for m in photo_g["members"]]
    ds.sort(key=lambda d: (not d["pedia"],) + dupes.keeper_score(d), reverse=True)
    ok(ds[0]["p"].endswith("_wapp.jpg"), "when copies aren't identical, the one not from AMU Pedia is kept")
    ok(dupes.is_pedia("x/AMU-Pedia_Lecture-1.pdf", {}) and dupes.is_pedia("x/a.pdf", {"credit": "Alquama Haider, AMUPedia"}), "AMU Pedia is recognised by name or credit")

    print("merging")
    path = dupes.merge([(paper_g["keep"], [m["p"] for m in paper_g["members"][1:]])], log=lambda *_: None)
    st = sej.load_state()
    ok(paper_g["keep"] in st and all(m["p"] not in st for m in paper_g["members"][1:]), "the copies leave the catalog")
    ok(set(st[paper_g["keep"]]["meta"]["credit"].split(", ")) == {"Ali", "Bilal", "Chand"}, "the kept file carries every credit")
    ok(set(st[paper_g["keep"]]["meta"].get("aka") or []) == {m["p"] for m in paper_g["members"][1:]}, "the kept file remembers every other name (aka)")
    ok(all(os.path.exists(os.path.join(root, "_Inbox", "_Duplicates", m["p"])) for m in paper_g["members"][1:])
       and not any(os.path.exists(os.path.join(root, m["p"])) for m in paper_g["members"][1:]), "their local copies moved to _Inbox/_Duplicates")
    g = dupes.gone(st)
    ok(all(g.get(m["p"]) == paper_g["keep"] for m in paper_g["members"][1:]), "old links lead to the kept file")
    r = subprocess.run([sys.executable, "tools/sej.py", "check"], capture_output=True, text=True)
    ok("0 problems" in r.stdout, "catalog checks clean: " + r.stdout.strip()[-80:])
    ok(json.load(open(path))["source"]["kind"] == "dedup", "one change set, marked as a duplicates merge")

    print("a file in two courses")
    B = "Faculty-of-Science/BCA/Sem5/CCB551_Operating-System-and-System-Programming"
    keep = paper_g["keep"]
    for q in (f"{B}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf", f"{B}/PYQs-and-Assignments/OS-Midsem.pdf"):
        os.makedirs(os.path.dirname(os.path.join(root, q)), exist_ok=True)
        shutil.copy(os.path.join(root, keep), os.path.join(root, q))
    data = open(os.path.join(root, keep), "rb").read()
    sej.write_change([{"op": "add", "p": q, "s": len(data), "h": hashlib.sha256(data).hexdigest(), "t": 50 + i, "meta": {"credit": c}}
                      for i, (q, c) in enumerate(((f"{B}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf", "Hina"),
                                                  (f"{B}/PYQs-and-Assignments/OS-Midsem.pdf", "Imran")))], {"kind": "local"}, "bca")
    st = sej.load_state()
    g = next(g for g in dupes.find(log=lambda *_: None)["groups"] if g["kind"] == "identical" and any(m["p"] == keep for m in g["members"]))
    ok(not g["same_course"] and len(g["members"]) == 3, "the same paper in B.Tech and twice in BCA is one group across courses")
    pairs, everyone = dupes.per_course([m["p"] for m in g["members"]], st)
    dupes.merge(pairs, log=lambda *_: None, credit_all=everyone)
    st = sej.load_state()
    kept = [m["p"] for m in g["members"] if m["p"] in st]
    ok(len(kept) == 2 and keep in kept and f"{B}/PYQs-and-Assignments/Mid-Sem-1_2024-25.pdf" in kept, "each course keeps its own copy")
    ok(all(set(st[p]["meta"]["credit"].split(", ")) == {"Ali", "Bilal", "Chand", "Hina", "Imran"} for p in kept), "both kept copies carry every credit")

    print("not duplicates / new uploads")
    dupes.save_ignore(dupes.ignore_keys(photo_g["members"]))
    ok(not any(any(m["p"].endswith(".jpg") for m in g["members"]) for g in dupes.find(log=lambda *_: None)["groups"]), "'not duplicates' is remembered")
    ix = dupes.Index(sej.load_state())
    fresh = resave_with_metadata(paper, "From Classroom")
    open(os.path.join(root, "upload.pdf"), "wb").write(fresh)
    hits = ix.match_file(dupes.parse(pagehash.fingerprint(os.path.join(root, "upload.pdf"))))
    ok(any(k == "same" and paper_g["keep"] in ix.paths[i] for k, i, *_ in hits), "a new upload of the same paper (Classroom metadata) is recognised")

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{PASS} checks passed")


if __name__ == "__main__":
    main()
