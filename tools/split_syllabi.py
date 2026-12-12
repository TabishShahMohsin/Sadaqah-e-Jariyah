#!/usr/bin/env python3
"""Cut each programme's official syllabus PDF into one syllabus per course: <course>/Syllabus/<CODE>_Syllabus.pdf.

    python3 tools/split_syllabi.py [programme-id …]           # dry run: how many courses each programme gets
    python3 tools/split_syllabi.py [programme-id …] --write   # write the PDFs and one catalog change set

A course's syllabus starts on the page whose top names its code (spaces and hyphens ignored) and runs until the
next course's start (at most 6 pages). Pages that list many codes (course tables) are skipped, and a start page
that doesn't carry the course's title words is left out rather than guessed. Courses that already have a
syllabus file are skipped."""
import hashlib, json, logging, os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sej  # noqa: E402

logging.disable(logging.WARNING)
norm = lambda s: re.sub(r"[\s\-–]+", "", s or "")


def main():
    from pypdf import PdfReader, PdfWriter
    write = "--write" in sys.argv
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    pg = json.load(open(os.path.join(sej.REPO, "catalog", "programmes.json")))
    st = sej.load_state()
    has = {re.sub(r"/Syllabus/[^/]+$", "", p) for p in st if "/Syllabus/" in p}
    ops, total = [], 0
    for prog in pg["programmes"]:
        if only and prog["id"] not in only or not prog.get("published"):
            continue
        own = {}
        for items in prog["semesters"].values():
            for it in items:
                own.setdefault(it["c"], it["p"])
        need = {c: p for c, p in own.items() if p not in has}
        syl = prog.get("official", []) if "--all-docs" in sys.argv else \
            ([o for o in prog.get("official", []) if re.search(r"(?i)syllab", o)] or prog.get("official", []))
        syl = [s for s in syl if s.lower().endswith(".pdf") and os.path.exists(os.path.join(sej.REPO, s))]
        if not need or not syl:
            continue
        found = {}
        for src in syl:
            try:
                r = PdfReader(os.path.join(sej.REPO, src))
                texts = [norm(p.extract_text()) for p in r.pages]
            except Exception:  # noqa: BLE001
                continue
            heads = []
            for i, t in enumerate(texts):
                if sum(1 for c in own if c in t) >= 4:
                    continue
                top = t[:600]
                hit = [c for c in own if c in top]
                if hit:
                    c = min(hit, key=top.find)
                    if not heads or heads[-1][1] != c:
                        heads.append((i, c))
            # no code on the page: a page whose top carries the course's full title starts that course
            tnorm = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower().replace("&", "and"))
            tops = [tnorm(r.pages[i].extract_text())[:400] for i in range(len(texts))]
            starts = {i for i, _ in heads}
            for c in need:
                if c in {x[1] for x in heads}:
                    continue
                title = tnorm(pg["courses"].get(own[c], {}).get("title", ""))
                if len(title) < 12:
                    continue
                hits = [i for i, t in enumerate(tops) if title in t and i not in starts
                        and sum(1 for cc in own if cc in texts[i]) < 4
                        and not re.search(r"coursestructure|coursecategory|semesterscheme|sno", t[:300])]
                if len(hits) == 1:
                    heads.append((hits[0], c))
                    starts.add(hits[0])
            # still missing: the code or the full title a little lower on the page (a form-style header puts it
            # below "Course Title"/"Credits" boxes, or prints the code cut off)
            for c in need:
                if c in {x[1] for x in heads}:
                    continue
                title = tnorm(pg["courses"].get(own[c], {}).get("title", ""))
                hits = [i for i, t in enumerate(texts) if i not in starts and sum(1 for cc in own if cc in t) < 2
                        and (c in t[:1500] or (len(title) >= 12 and title in tnorm(t)[:900]))]
                if len(hits) == 1:
                    heads.append((hits[0], c))
                    starts.add(hits[0])
            heads.sort()
            for k, (i, c) in enumerate(heads):
                if c not in need or c in found:
                    continue
                j = heads[k + 1][0] if k + 1 < len(heads) else len(r.pages)
                title = pg["courses"].get(own[c], {}).get("title", "").lower()
                page = (r.pages[i].extract_text() or "").lower()
                ws = re.findall(r"[a-z]{4,}", title)
                if ws and sum(w in page for w in ws) / len(ws) < 0.5 and not re.search(r"\blab", title):
                    continue
                found[c] = (src, r, i, min(j, i + 6))
        print(f"{prog['id']:22} {len(found):3}/{len(need):3} courses without a syllabus now get one")
        total += len(found)
        if write:
            for c, (src, r, i, j) in found.items():
                dst = f"{own[c]}/Syllabus/{c}_Syllabus.pdf"
                if dst in st:
                    continue
                w = PdfWriter()
                for k in range(i, j):
                    w.add_page(r.pages[k])
                full = os.path.join(sej.REPO, dst)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as fh:
                    w.write(fh)
                b = open(full, "rb").read()
                ops.append({"op": "add", "p": dst, "s": len(b), "h": hashlib.sha256(b).hexdigest(), "t": int(time.time()),
                            "meta": {"credit": "AMU website (official)", "kind": "syllabus",
                                     "note": f"Pages {i + 1}-{j} of the official syllabus ({os.path.basename(src)})"}})
                st[dst] = {}
    print(total, "syllabi")
    if write and ops:
        print(sej.write_change(ops, {"kind": "official", "by": "maintainer",
                                     "note": "per-course syllabi cut from the programmes' official syllabi"}, "course-syllabi"))


if __name__ == "__main__":
    main()
