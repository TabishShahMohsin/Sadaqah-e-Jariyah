#!/usr/bin/env python3
"""
File the Engineering College Library's scanned exam papers into course folders.

The library posts one scanned PDF per (programme, semester, year) with every paper of that semester inside.
This reads the top of each page (OCR), finds where each paper starts and its course code, and writes each paper
to <course>/PYQs-and-Assignments/Sem-End_<YYYY-YY>[_<CODE>].pdf.

    python3 tools/library_papers.py ocr      # read page headers (resumable, stops after --budget seconds)
    python3 tools/library_papers.py plan     # decide where every paper goes  -> .sej-cache/library-plan.json + report
    python3 tools/library_papers.py apply    # write the papers (never overwrites; skips years a course already has)
    python3 tools/library_papers.py sets --write   # also keep each source file whole in <programme>/_General-PYQs

Source PDFs: _Sources/Library-Papers/SEJPYQ_<BT|BE|BA>_<prog>_S<sem>_<YYYY-YY>.pdf   (BA_ARCH: B.Arch)
"""
import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, "_Sources", "Library-Papers")
OCR = os.path.join(REPO, ".sej-cache", "library-ocr.json")
PLAN = os.path.join(REPO, ".sej-cache", "library-plan.json")
REPORT = os.path.join(REPO, ".sej-cache", "library-report.txt")
UMB = "Faculty-of-Engineering-and-Technology/BTech-and-BE"

PROG_BRANCH = {"AI": "Computer-Engineering", "CoE": "Computer-Engineering", "Auto": "Mechanical-Engineering",
               "ME": "Mechanical-Engineering", "ChE": "Chemical-Engineering", "CE": "Civil-Engineering",
               "EE": "Electrical-Engineering", "ECE": "Electronics-Engineering", "VLSI": "Electronics-Engineering",
               "FT": "Food-Technology", "PK": "Chemical-Technology", "FY": "First-Year-Common",
               "OE-Odd": "Shared-Courses", "OE-Even": "Shared-Courses"}
BARCH = "Faculty-of-Engineering-and-Technology/BArch"
FET = "Faculty-of-Engineering-and-Technology"
MT = f"{FET}/MTech"
# postgraduate files: SEJPYQ_<MT|MA|MP|MS>_<prog>_…  -> the programme folder their unplaced papers go to
PG_BASE = {"Civil": f"{MT}/Civil-Engineering", "Computer": f"{MT}/Computer-Engineering", "AI": f"{MT}/Computer-Engineering",
           "Electrical": f"{MT}/Electrical-Engineering", "Electronics": f"{MT}/Electronics-Engineering",
           "Mechanical": f"{MT}/Mechanical-Engineering", "Chemical": f"{MT}/Chemical-Engineering",
           "Petrochemical": f"{MT}/Chemical-Technology", "MST": f"{MT}/Applied-Physics", "Green": f"{MT}/Green-Energy",
           "Biomed": f"{MT}/Biomedical-Engineering", "Nano": f"{MT}/Nanotechnology", "OE": f"{MT}/Shared-Courses",
           "ARCH": f"{FET}/MArch", "PLAN": f"{FET}/MPlan", "POLY": f"{FET}/MSc-Polymer-Science"}


def base_of(prog, branch, deg="BT"):
    """the programme folder a library file's papers belong to"""
    if deg in ("MT", "MA", "MP", "MS"):
        return PG_BASE[prog]
    return BARCH if prog == "ARCH" else f"{UMB}/{branch}"


def branch_of(path):
    """the branch a course folder sits in: Computer-Engineering, Shared-Courses … or BArch"""
    parts = path.split("/")
    return parts[2] if path.startswith(UMB + "/") or path.startswith(MT + "/") else parts[1]


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as fh:
        json.dump(data, fh)
    os.replace(path + ".tmp", path)


def load(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


# ── 1. OCR the top of every page ───────────────────────────
def tesseract(png):
    try:
        env = dict(os.environ, OMP_THREAD_LIMIT="1")           # one thread per tesseract; we run several at once
        return subprocess.run(["tesseract", png, "stdout", "--psm", "6"], capture_output=True, text=True, timeout=90, env=env).stdout
    except subprocess.TimeoutExpired:
        return ""
    finally:
        os.unlink(png)


def cmd_ocr(a):
    # pdfium is not thread/fork safe: render pages here, one at a time, and let threads run tesseract
    import pypdfium2 as pdfium
    from concurrent.futures import ThreadPoolExecutor
    data = load(OCR, {})
    t0, done = time.time(), 0
    tmp = tempfile.mkdtemp(prefix="sej-ocr-")
    with ThreadPoolExecutor(a.workers) as ex:
        pending = []
        def drain(limit):
            nonlocal done
            while len(pending) > limit:
                f, i, fu = pending.pop(0)
                data[f]["pages"][str(i)] = fu.result()
                done += 1
                if done % 50 == 0:
                    save(OCR, data)
        for f in sorted(os.listdir(SRC)):
            if not f.endswith(".pdf") or time.time() - t0 > a.budget:
                continue
            try:
                doc = pdfium.PdfDocument(os.path.join(SRC, f))
            except Exception as e:  # noqa: BLE001
                data[f] = {"error": str(e)}
                continue
            entry = data.setdefault(f, {"n": len(doc), "pages": {}})
            entry["n"] = len(doc)
            for i in range(len(doc)):
                if str(i) in entry["pages"] or time.time() - t0 > a.budget:
                    continue
                page = doc[i]
                w, h = page.get_size()
                img = page.render(scale=1250 / max(w, 1), crop=(0, h * 0.68, 0, 0)).to_pil().convert("L")
                png = os.path.join(tmp, f"{len(pending)}-{i}-{f}.png")
                img.save(png)
                pending.append((f, i, ex.submit(tesseract, png)))
                drain(a.workers * 2)
            doc.close()
        drain(0)
    save(OCR, data)
    left = sum(v.get("n", 0) - len(v.get("pages", {})) for v in data.values() if "n" in v)
    unseen = sum(1 for f in os.listdir(SRC) if f.endswith(".pdf") and f not in data)
    print(f"read {done} page headers this run; {left} pages left in started files, {unseen} files not started"
          + ("  → run again" if left or unseen else "  → done, now run: plan"))


# ── 2. where does each paper go ────────────────────────────
CODE = re.compile(r"(?<![A-Za-z0-9])(E?[A-Z]{2,4})\s?[-.]?\s?([0-9OIlSB]{3,4})(?![0-9])")
START = re.compile(r"(?i)(course\s*(no|code|number|title)|max(imum)?\.?\s*marks|time\s*[:\-]?\s*\d|full\s*marks|examination|exam\s*\d{4}|semester\s*(end|exam)|instructions)")


def fix_code(letters, digits):
    letters = letters.replace("0", "O").upper()
    digits = digits.translate(str.maketrans("OIlSB", "01158"))
    return letters + digits


def course_index():
    """every code we know -> the course folder that should receive its papers"""
    idx = {}
    pg = load(os.path.join(REPO, "catalog", "programmes.json"), {})
    for path, c in pg.get("courses", {}).items():
        for code in c.get("codes", []) + c.get("be", []) + c.get("old", []):
            idx.setdefault(code, path)
        for code in c.get("old", []):                 # B.Arch's revised studio codes (AR251N) are printed without the N
            if re.fullmatch(r"[A-Z]{2,4}\d{3}[A-Z]", code):
                idx.setdefault(code[:-1], path)
    cre = re.compile(r"^((?:[A-Z]{2,4}\d{3,4})(?:-[A-Z]{2,4}\d{3,4})*)_")
    for dirpath, dirnames, _ in [w for root in (UMB, BARCH) for w in os.walk(os.path.join(REPO, root))]:
        for d in dirnames:
            m = cre.match(d)
            if m:
                rel = os.path.relpath(os.path.join(dirpath, d), REPO).replace(os.sep, "/")
                for code in m.group(1).split("-"):
                    idx.setdefault(code, rel)
    return idx


NOISE = re.compile(r"(?i)examination|semester|session|maximum|marks|credits|duration|time|b\.?\s?tech|b\.?\s?e\.|autumn|winter|spring|page|^\(?\s*[A-Z]+\s+ENGINEERING\s*\)?$|^\(.*\)$")


def title_near(text, code):
    """the course title is printed on the line just above the code (or on the code's line)"""
    lines = [l.strip(" |*/:;.,'\"-") for l in text.splitlines()]
    for k, l in enumerate(lines):
        flat = re.sub(r"[\s\-.]", "", l).upper()
        if code[-6:].replace(" ", "") in flat or code in flat:
            same = re.sub(r"(?<![A-Za-z])E?[A-Z]{2,4}\s?[-.]?\s?\d{3,4}.*$", "", l).strip(" -:,")
            for cand in ([same] if len(same) > 6 else []) + [lines[j] for j in (k - 1, k - 2) if j >= 0]:
                c = re.sub(r"[^A-Za-z&,()\- ]", " ", cand)
                c = re.sub(r"\s+", " ", c).strip(" -,")
                letters = [ch for ch in c if ch.isalpha()]
                if len(letters) >= 6 and sum(ch.isupper() for ch in letters) / len(letters) > .7 and not NOISE.search(c):
                    return c.title().replace(" And ", " and ").replace(" Of ", " of ").replace(" In ", " in ")
    return ""


ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "1": "1", "2": "2", "3": "3", "4": "4", "il": "2", "ll": "2", "lil": "3", "iil": "3"}


def norm_title(t):
    """lower-case words without filler; a trailing part number (I, II, -1…) is kept as one token: '#2'"""
    t = t.lower().replace("&", " and ")
    for a, b in ((r"\bengg\b\.?", "engineering"), (r"\bmgmt\b", "management"), (r"\btech\b\.?", "technology")):
        t = re.sub(a, b, t)
    t = re.sub(r"\blab(oratory)?\b", "lab", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    ws = [w for w in t.split() if w not in ("and", "of", "the", "old", "new")]
    if ws and ws[-1] in ROMAN:
        ws[-1] = "#" + ROMAN[ws[-1]]
    elif ws and len(ws[-1]) == 1:                     # an unreadable part number ("H" for "II"): mark it unknown
        ws[-1] = "#?"
    return " ".join(ws)


def same_course(a, b):
    """fuzzy title match that never confuses part I with part II"""
    pa = a.split()[-1] if a.split() and a.split()[-1].startswith("#") else ""
    pb = b.split()[-1] if b.split() and b.split()[-1].startswith("#") else ""
    if pa != pb or "#?" in (pa, pb):
        return False
    if difflib.SequenceMatcher(None, a, b).ratio() < 0.88:
        return False
    # every word must have a near-identical partner: 'organic' is not 'inorganic', 'thermal' is not 'thermodynamics'
    wa, wb = [w for w in a.split() if not w.startswith("#")], [w for w in b.split() if not w.startswith("#")]
    near = lambda w, ws: any(difflib.SequenceMatcher(None, w, x).ratio() >= 0.9 for x in ws)
    return all(near(w, wb) for w in wa) and all(near(w, wa) for w in wb)


def title_index():
    """(branch, normalised title) -> course folder, for courses in the current curricula"""
    out = {}
    pg = load(os.path.join(REPO, "catalog", "programmes.json"), {})
    for path, c in pg.get("courses", {}).items():
        out.setdefault((branch_of(path), norm_title(c.get("title", ""))), path)
    return out


def resolve(code, idx):
    """code as printed on the paper -> (folder, how)"""
    bases = [(code, "exact")]
    if code.startswith("E") and len(code) >= 8:
        bases.append((code[1:], "be"))                                     # B.E. paper of a B.Tech course
    for base, how in bases:
        if base in idx:
            return idx[base], how
    for base, how in bases:
        for alt in (base[:-1] + "2", base[:-1] + "0"):                   # 2017/2021 scheme <-> 2023 scheme
            if alt in idx:
                return idx[alt], "scheme" if how == "exact" else "be+scheme"
    return None, None


def cmd_plan(a):
    data = load(OCR, {})
    idx = course_index()
    tidx = title_index()
    plan, report = [], []
    for f, v in sorted(data.items()):
        if a.only and not f.startswith(a.only):
            continue
        if "pages" not in v:
            report.append(f"SKIP {f}: {v.get('error')}")
            continue
        m = re.match(r"SEJPYQ_(BT|BE|BA|MT|MA|MP|MS)_(.+?)_S(\d+)_(\d{4}-\d{2}|unknown)", f)
        if not m:
            continue
        deg, prog, sem, year = m.groups()
        n = v["n"]
        heads = [v["pages"].get(str(i), "") for i in range(n)]
        starts = []
        for i, t in enumerate(heads):
            codes = [fix_code(*c) for c in CODE.findall(t)]
            codes = [c for c in codes if not re.fullmatch(r"(MAX|TIME|PAGE|NOTE|SEM|PART|UNIT)\d+", c)]
            if START.search(t) and codes:
                starts.append((i, codes))
            elif i == 0:
                starts.append((0, codes))
        papers = []
        for k, (i, codes) in enumerate(starts):
            end = starts[k + 1][0] - 1 if k + 1 < len(starts) else n - 1
            papers.append((i, end, codes))
        for i, end, codes in papers:
            dest, how, code = None, None, None
            for c in codes:
                dest, how = resolve(c, idx)
                if dest:
                    code = c
                    break
            branch = "BArch" if prog == "ARCH" and deg == "BA" else PROG_BRANCH.get(prog, "Shared-Courses")
            base = base_of(prog, branch, deg)
            if deg in ("MT", "MA", "MP", "MS"):
                branch = base.split("/")[-1]
            title = title_near(heads[i], codes[0]) if codes else ""
            if codes and re.match(r"E?AR", codes[0]) and deg in ("BT", "BE"):   # B.Arch papers bound into the first-year files
                branch, base = "BArch", BARCH
            if not dest and title:                                   # older codes: match the printed title
                for br in (branch, "Shared-Courses", "First-Year-Common"):
                    lab = "lab" in norm_title(title).split()
                    keys = [k[1] for k in tidx if k[0] == br and ("lab" in k[1].split()) == lab]   # theory never matches a lab
                    nt = norm_title(title)
                    hit = [k for k in keys if same_course(nt, k)]
                    if hit:
                        hit.sort(key=lambda k: -difflib.SequenceMatcher(None, nt, k).ratio())
                        dest, how, code = tidx[(br, hit[0])], "title", codes[0]
                        break
            if dest:
                primary = dest.rsplit("/", 1)[-1].split("_")[0].split("-")
                suffix = "" if code in primary else f"_{code}"
                out = f"{dest}/PYQs-and-Assignments/Sem-End_{year}{suffix}.pdf"
            elif codes and title:                                    # a course from an older scheme: its own folder
                old = f"{codes[0]}_{re.sub(r'[^A-Za-z0-9]+', '-', title).strip('-')[:70]}"
                out = f"{base}/_Old-Syllabus-Subjects/{old}/PYQs-and-Assignments/Sem-End_{year}.pdf"
                how = "old-course"
            else:
                label = f"{deg}_{prog}_S{sem}_{year}"
                guess = codes[0] if codes else "unread"
                out = f"{base}/_Library-Papers-Unsorted/{label}_{guess}_p{i + 1}-{end + 1}.pdf"
            plan.append({"src": f, "pages": [i, end], "dst": out, "code": code or (codes[0] if codes else None), "title": title, "how": how or "unsorted", "year": year})
    # one folder per old code, named with the title most papers agree on
    JUNK = re.compile(r"(?i)course|department|faculty|university|engineering$|^[a-z]{1,3}$|m\.?\s?tech|m\.?\s?sc|semester|examination|session")
    votes = {}
    for p in plan:
        if p["how"] == "old-course" and p["title"] and not JUNK.search(p["title"]):
            key = (p["dst"].split("/_Old-Syllabus-Subjects/")[0], p["code"])
            votes.setdefault(key, []).append(p["title"])
    for p in plan:
        if p["how"] != "old-course":
            continue
        root = p["dst"].split("/_Old-Syllabus-Subjects/")[0]
        ts = votes.get((root, p["code"]))
        best = max(set(ts), key=ts.count) if ts else p["title"]
        if JUNK.search(best or ""):                  # only a page heading was read, not the course title
            p["how"] = "unsorted"
            p["dst"] = f"{root}/_Library-Papers-Unsorted/{p['src'][7:-4]}_{p['code']}_p{p['pages'][0] + 1}-{p['pages'][1] + 1}.pdf"
            continue
        name = f"{p['code']}_{re.sub(r'[^A-Za-z0-9]+', '-', best).strip('-')[:70]}"
        p["dst"] = f"{root}/_Old-Syllabus-Subjects/{name}/PYQs-and-Assignments/Sem-End_{p['year']}.pdf"
    # skip years a course already has from earlier collections
    for p in plan:
        if p["how"] == "unsorted":
            continue
        folder = os.path.join(REPO, os.path.dirname(p["dst"]))
        have = os.listdir(folder) if os.path.isdir(folder) else []
        stem = os.path.basename(p["dst"])[:-4]
        if any(h.startswith(f"Sem-End_{p['year']}") and (h[:-4] == stem or "_" not in stem[len('Sem-End_' + p['year']):]) for h in have):
            p["skip"] = "course already has this year's paper"
    # two papers landing on one name -> _2, _3
    seen = {}
    for p in plan:
        if p.get("skip"):
            continue
        d = p["dst"]
        if d in seen:
            seen[d] += 1
            p["dst"] = d[:-4] + f"_{seen[d]}.pdf"
        else:
            seen[d] = 1
    save(PLAN, plan)
    from collections import Counter
    c = Counter(("skip" if p.get("skip") else p["how"]) for p in plan)
    with open(REPORT, "w") as fh:
        fh.write("\n".join(report) + "\n")
        for p in plan:
            fh.write(f"{p.get('skip') or p['how']:10} {p['src']} p{p['pages'][0] + 1}-{p['pages'][1] + 1}  {p['code']}  -> {p['dst']}\n")
    print(f"{len(plan)} papers found: " + ", ".join(f"{k} {v}" for k, v in c.most_common()))
    print(f"details: {os.path.relpath(REPORT, REPO)}")


def cmd_apply(a):
    from pypdf import PdfReader, PdfWriter
    plan = load(PLAN, [])
    readers, made = {}, 0
    for p in plan:
        if p.get("skip"):
            continue
        dst = os.path.join(REPO, p["dst"])
        if os.path.exists(dst):
            continue
        r = readers.get(p["src"]) or readers.setdefault(p["src"], PdfReader(os.path.join(SRC, p["src"])))
        w = PdfWriter()
        for i in range(p["pages"][0], p["pages"][1] + 1):
            w.add_page(r.pages[i])
        w.add_metadata({"/Title": os.path.basename(dst)[:-4], "/Author": "", "/Creator": "", "/Producer": ""})
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as fh:
            w.write(fh)
        made += 1
        if len(readers) > 6:
            readers.clear()
    print(f"wrote {made} papers")


DEG_LABEL = {"BT": "B-Tech", "BE": "B-E", "BA": "B-Arch", "MT": "M-Tech", "MA": "M-Arch", "MP": "M-Plan", "MS": "M-Sc"}


def cmd_sets(a):
    """Every library file as it was posted (all papers of one semester's exam together), next to the per-course
    papers: <programme>/_General-PYQs/<Degree>-<prog>_Sem<N>_Sem-End_<YYYY-YY>_All-Papers.pdf."""
    import hashlib
    import shutil
    sys.path.insert(0, HERE)
    import sej
    st = sej.load_state()
    ops = []
    for f in sorted(os.listdir(SRC)):
        m = re.match(r"SEJPYQ_(BT|BE|BA|MT|MA|MP|MS)_(.+?)_S(\d+)_(\d{4}-\d{2}|unknown)(?:-(\d+))?\.pdf$", f)
        if not m:
            continue
        deg, prog, sem, year, k = m.groups()
        branch = PROG_BRANCH.get(prog, "")
        if deg not in ("MT", "MA", "MP", "MS") and prog != "ARCH" and not branch:
            continue
        base = base_of(prog, branch, deg)
        label = DEG_LABEL[deg] if deg in ("BA", "MA", "MP", "MS") else f"{DEG_LABEL[deg]}-{prog}"
        dst = f"{base}/_General-PYQs/{label}_Sem{sem}_Sem-End_{year if year != 'unknown' else 'Year-Unknown'}{'_Set-' + k if k else ''}_All-Papers.pdf"
        if dst in st:
            continue
        src = os.path.join(SRC, f)
        b = open(src, "rb").read()
        ops.append({"op": "add", "p": dst, "s": len(b), "h": hashlib.sha256(b).hexdigest(), "t": int(time.time()),
                    "meta": {"credit": "Engineering College Library", "rights": "permission: Engineering College Library",
                             "note": "The library's scan of this semester's end-semester papers, all courses together; each "
                                     "paper is also in its course's PYQs-and-Assignments."}})
        if a.write:
            full = os.path.join(REPO, dst)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if not os.path.exists(full):
                shutil.copyfile(src, full)
        st[dst] = {}
    print(len(ops), "whole-semester paper sets", "" if a.write else "(dry run: --write to add them)")
    if a.write and ops:
        print(sej.write_change(ops, {"kind": "official", "by": "maintainer", "credit": "Engineering College Library",
                                     "note": "Whole-semester question-paper sets from the Engineering College Library"},
                               "library-paper-sets"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["ocr", "plan", "apply", "sets"])
    ap.add_argument("--write", action="store_true", help="sets: add the files (else a dry run)")
    ap.add_argument("--budget", type=float, default=150, help="seconds per ocr run")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--only", default="", help="plan only source files whose name starts with this (e.g. SEJPYQ_BA_)")
    a = ap.parse_args()
    {"ocr": cmd_ocr, "plan": cmd_plan, "apply": cmd_apply, "sets": cmd_sets}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
