#!/usr/bin/env python3
"""Split question-paper PDFs that hold more than one paper.

Two kinds of file are split:
- a whole semester's set (every course's paper together, pages sometimes out of order), usually in
  <branch>/_General-PYQs: each paper goes to its own course's PYQs-and-Assignments;
- a course's collection of several years' papers: each paper becomes its own file in the course.

    python3 tools/split_papers.py list                 # the candidate files
    python3 tools/split_papers.py read [--budget S]    # look at every page (the AI reads the page image; resumable)
    python3 tools/split_papers.py plan                 # which pages make which paper, and where each goes
    python3 tools/split_papers.py apply                # write the papers; the original goes once all its pages are placed

A file is split only when its pages hold at least two papers. Pages whose course can't be told stay together in
a smaller …_Unsorted-Pages file where the original was, so nothing is kept twice and nothing is lost. Topic-wise
question banks, solutions, assignments and notes are not touched."""
import argparse, base64, difflib, hashlib, io, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sej, rules  # noqa: E402

REPO = sej.REPO
CACHE = os.path.join(REPO, ".sej-cache", "split-papers.json")
PLAN = os.path.join(REPO, ".sej-cache", "split-papers-plan.json")
INC = re.compile(r"(?i)collection|unsorted|all-papers|all-courses|papers?[-_]|sem-end-papers|_(19|20)\d\d-(19|20)\d\d|"
                 r"paper-set|prof-papers|terminal-papers|_papers\b|question-bank")
EXC = re.compile(r"(?i)compilation|handwritten|solution|solved|answer|assignment|tutorial|quiz|notes")
EXAMS = {"sem-end": "Sem-End", "mid-sem": "Mid-Sem", "sessional": "Z_Sessional", "prof": "Prof-Exam",
         "terminal": "Z_Terminal", "supplementary": "Sem-End-Supplementary", "unknown": "Paper"}


def load(p, d):
    try:
        return json.load(open(p))
    except (OSError, ValueError):
        return d


def candidates(st):
    from pypdf import PdfReader
    out = []
    for p, e in st.items():
        n = os.path.basename(p)
        if e.get("link") or not p.lower().endswith(".pdf") or not ("/PYQs-and-Assignments/" in p or "/_General-PYQs/" in p):
            continue
        if "Library" in ((e.get("meta") or {}).get("credit") or "") or not INC.search(n) or EXC.search(n):
            continue
        try:
            pages = len(PdfReader(os.path.join(REPO, p)).pages)
        except Exception:  # noqa: BLE001
            continue
        if pages >= 3:
            out.append((p, pages))
    return sorted(out)


def page_image(path, i):
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(os.path.join(REPO, path))
    pg = doc[i]
    w, _ = pg.get_size()
    img = pg.render(scale=1000 / max(w, 1)).to_pil().convert("L")
    b = io.BytesIO()
    img.save(b, "JPEG", quality=70)
    doc.close()
    return base64.b64encode(b.getvalue()).decode()


PROMPT = ("This is page {i} of a PDF of AMU (Aligarh Muslim University) question papers. Look at the page and answer "
          "JSON only:\n{{\"start\": true if this page BEGINS a question paper (university/exam header, course code or "
          "title, time and maximum marks at the top) else false,\n \"exam\": one of sem-end, mid-sem, sessional, prof, "
          "terminal, supplementary, unknown,\n \"session\": the academic session as YYYY-YY if printed (an exam in "
          "Nov/Dec 2019 is 2019-20; in Apr/May/June 2020 is 2019-20) else null,\n \"code\": the course code exactly as "
          "printed (e.g. CEC3132, MBBS203) else null,\n \"title\": the course title as printed else null,\n \"kind\": "
          "one of paper (questions of an exam), answers (solutions), bank (questions grouped by topic, not an exam), "
          "other}}\nText the PDF carries on this page (may be empty for scans): {text}")


def read_page(path, i, text, img):
    from sorter import llm
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}},
               {"type": "text", "text": PROMPT.format(i=i + 1, text=text[:700])}]
    for _ in range(3):
        try:
            r = llm.client()({"max_tokens": 220, "messages": [{"role": "user", "content": content}]})
            return json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
        except Exception:  # noqa: BLE001
            time.sleep(2)
    return None


def cmd_list(a):
    c = candidates(sej.load_state())
    for p, n in c:
        print(f"{n:4} {p}")
    print(len(c), "files,", sum(n for _, n in c), "pages")


def cmd_read(a):
    from pypdf import PdfReader
    st = sej.load_state()
    data = load(CACHE, {})
    jobs = []
    for p, n in candidates(st):
        h = st[p].get("h")
        ent = data.setdefault(p, {"h": h, "pages": {}})
        if ent.get("h") != h:
            ent.update(h=h, pages={})
        texts = None
        for i in range(n):
            if str(i) not in ent["pages"]:
                if texts is None:
                    texts = [(x.extract_text() or "") for x in PdfReader(os.path.join(REPO, p)).pages]
                jobs.append((p, i, re.sub(r"\s+", " ", texts[i])))
    # pdfium is not thread safe: pages are rendered here, a batch at a time; the AI calls run in threads
    t0, done = time.time(), 0
    with ThreadPoolExecutor(8) as ex:
        for k in range(0, len(jobs), 32):
            if time.time() - t0 > a.budget:
                break
            batch = [(p, i, t, page_image(p, i)) for p, i, t in jobs[k:k + 32]]
            for (p, i, _, _), r in zip(batch, ex.map(lambda j: read_page(*j), batch)):
                if r is not None:
                    data[p]["pages"][str(i)] = r
                    done += 1
            json.dump(data, open(CACHE, "w"), indent=0)
    print(f"read {done} of {len(jobs)} pages left; {sum(len(e['pages']) for e in data.values())} read in all")


def course_index():
    pg = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    pubs = {p["id"] for p in pg["programmes"] if p.get("published")}
    idx, titles = {}, []
    for k, v in pg["courses"].items():
        if not any(i in pubs for i in v.get("progs", {})):
            continue
        for c in v.get("codes", []) + v.get("old", []) + v.get("be", []):
            idx.setdefault(re.sub(r"[^A-Z0-9]", "", c.upper()), k)
        titles.append((v["title"], k))
    for k in sej.courses(sej.load_state()):
        if "Department-of" in k:                    # a mis-named folder is not a course
            continue
        for c in os.path.basename(k).split("_")[0].split("-"):
            idx.setdefault(re.sub(r"[^A-Z0-9]", "", c.upper()), k)
    return idx, titles


def owner(path):
    """the course a file sits in, if it sits in one"""
    m = re.match(r"(.+?)/(PYQs-and-Assignments)/", path)
    return m.group(1) if m else None


def where(paper, src, idx, titles):
    """the course a paper belongs to: by its code, unless the printed title clearly names another course"""
    dest, how = where0(paper, src, idx, titles)
    if how == "code" and paper.get("title"):
        t = {k: x for x, k in titles}
        w = lambda x: set(re.findall(r"[a-z]{3,}", (x or "").lower())) - {"and", "the", "paper", "engineering"}
        own = t.get(dest) or os.path.basename(dest).split("_", 1)[-1].replace("-", " ")
        if len(w(paper["title"])) >= 2 and not (w(paper["title"]) & w(own)):
            by_title = where0({"title": paper["title"]}, src if "/_General-PYQs/" in src else src.split("/PYQs-and-Assignments/")[0].rsplit("/", 1)[0] + "/_General-PYQs/x", idx, titles)
            if by_title[0]:
                return by_title[0], "title (the code pointed elsewhere)"
    return dest, how


def where0(paper, src, idx, titles):
    code = re.sub(r"[^A-Z0-9]", "", (paper.get("code") or "").upper())
    if code:
        bases = [code] + ([code[1:]] if code.startswith("E") and len(code) >= 8 else [])
        for c in bases + [b[:-1] + d for b in bases for d in "20" if b[-1:].isdigit()]:   # 2017/2021 scheme <-> 2023 scheme
            if c in idx:
                return idx[c], "code"
    own = owner(src)
    if own:
        return own, "file's course"
    # by the printed title: a course whose title words all appear in it ("COMMUNITY MEDICINE PAPER-I"), the longest
    # such title winning, or a near-identical title; only courses of the same faculty
    words = lambda x: [w for w in re.findall(r"[a-z]+", x.lower().replace("&", " and ")) if w not in ("and", "of", "the", "paper", "i", "ii", "iii")]
    t = words(paper.get("title") or "")
    if not t or len(" ".join(t)) <= 6:
        return None, None
    # look in the file's own branch first, then its whole faculty (never a postgraduate course for an undergraduate set)
    branch = src.split("/_General-PYQs/")[0] if "/_General-PYQs/" in src else src.rsplit("/", 4)[0]
    pg = lambda k: bool(re.search(r"/(MTech|MArch|MPlan|MSc-|MCA)", k))
    scopes = [branch, src.split("/")[0]]
    for scope in scopes:
        pool = [(x, k) for x, k in titles if k.startswith(scope + "/") and (pg(k) == pg(src) or scope == branch)]
        cands = [(len(words(x)), k) for x, k in pool if len(words(x)) >= 2 and set(words(x)) <= set(t)]
        if cands:
            n = max(cands)[0]
            best = {k for m, k in cands if m == n}
            if len(best) == 1:
                return best.pop(), "title"
        near = sorted(((difflib.SequenceMatcher(None, " ".join(t), " ".join(words(x))).ratio(), k) for x, k in pool), reverse=True)
        if near and near[0][0] >= 0.9 and (len(near) == 1 or near[1][0] < near[0][0] - 0.03):
            return near[0][1], "title"
    return None, None


def cmd_plan(a):
    data = load(CACHE, {})
    st = sej.load_state()
    idx, titles = course_index()
    plan, stats = {}, {"split": 0, "papers": 0, "kept": 0}
    for src, ent in sorted(data.items()):
        if src not in st:
            continue
        pages = [ent["pages"].get(str(i)) for i in range(len(ent["pages"]))]
        if None in pages or not pages:
            continue
        papers, cur = [], None
        for i, r in enumerate(pages):
            code = re.sub(r"[^A-Z0-9]", "", (r.get("code") or "").upper())
            if not re.match(r"[A-Z]{2,}\d", code):          # a bare number is the paper's serial, not a course code
                code = ""
            r["code"] = code or None
            new = cur is None or (r.get("start") and r.get("kind") == "paper") or \
                (code and cur.get("code") and code != cur["code"])
            if new:
                cur = {"code": code or None, "title": r.get("title"), "exam": r.get("exam") or "unknown",
                       "session": r.get("session"), "kind": r.get("kind"), "pages": []}
                papers.append(cur)
            cur["pages"].append(i)
            for k in ("session", "title", "code"):
                if not cur.get(k) and r.get(k):
                    cur[k] = re.sub(r"[^A-Z0-9]", "", r[k].upper()) if k == "code" else r[k]
        real = [p for p in papers if p["kind"] == "paper"]
        if len(real) < 2 or not any(where(p, src, idx, titles)[0] for p in real):
            stats["kept"] += 1
            continue
        out = []
        for p in papers:
            dest, how = where(p, src, idx, titles) if p["kind"] == "paper" else (None, None)
            out.append({**p, "dest": dest, "how": how})
        plan[src] = out
        stats["split"] += 1
        stats["papers"] += sum(1 for p in out if p["dest"])
    json.dump(plan, open(PLAN, "w"), indent=1)
    for src, out in plan.items():
        print(src.split("/", 2)[-1])
        for p in out:
            print(f"   p{p['pages'][0] + 1}-{p['pages'][-1] + 1} {p['exam']:9} {p.get('session') or '?':8} {p.get('code') or '':10} "
                  f"-> {(p['dest'] or 'stays (course unknown)').split('/', 2)[-1][:80]}")
    print(stats)


def session_of(s):
    m = re.search(r"((?:19|20)\d\d)\s*[-–/]\s*(\d{2,4})", s or "")
    if m:
        return f"{m.group(1)}-{m.group(2)[-2:]}"
    m = re.search(r"(?:19|20)\d\d", s or "")
    return m.group(0) if m else "Year-Unknown"


def cmd_apply(a):
    from pypdf import PdfReader, PdfWriter
    plan = load(PLAN, {})
    st = sej.load_state()
    taken, ops = set(st), []
    for src, papers in plan.items():
        if src not in st:
            continue
        meta = st[src].get("meta") or {}
        r = PdfReader(os.path.join(REPO, src))
        left = [i for p in papers if not p["dest"] for i in p["pages"]]
        for p in papers:
            if not p["dest"]:
                continue
            own = os.path.basename(p["dest"]).split("_")[0]
            code = p.get("code") or ""
            tag = f"_{code}" if code and code not in re.sub(r"[^A-Z0-9]", "", own) else ""
            base = f"{p['dest']}/PYQs-and-Assignments/{EXAMS.get(p['exam'], 'Paper')}_{session_of(p.get('session'))}{tag}"
            dst, k = base + ".pdf", 2
            while dst in taken:
                dst, k = f"{base}_{k}.pdf", k + 1
            taken.add(dst)
            ops.append(write(r, p["pages"], dst, {**meta, "note": f"Cut from {os.path.basename(src)} (pages "
                             f"{p['pages'][0] + 1}-{p['pages'][-1] + 1})"}))
        if left:                                   # pages no course could be told for stay together, smaller
            rest = re.sub(r"(_Unsorted-Pages)?\.pdf$", "_Unsorted-Pages.pdf", src)
            if rest == src:
                rest = src[:-4] + "_Rest.pdf"
            ops.append(write(r, left, rest, {**meta, "note": f"Pages of {os.path.basename(src)} whose course could not be told"}))
        ops.append({"op": "remove", "p": src, "reason": "split into its papers (tools/split_papers.py)"})
    print(len(ops), "ops")
    if ops and a.write:
        print(sej.write_change(ops, {"kind": "reorganise", "by": "maintainer",
                                     "note": "Question-paper sets and collections split into single papers, each in its course"}, "split-papers"))
        for op in ops:
            if op["op"] == "remove" and os.path.exists(os.path.join(REPO, op["p"])):
                os.remove(os.path.join(REPO, op["p"]))


def write(r, pages, dst, meta):
    from pypdf import PdfWriter
    w = PdfWriter()
    for i in pages:
        w.add_page(r.pages[i])
    full = os.path.join(REPO, dst)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as fh:
        w.write(fh)
    b = open(full, "rb").read()
    return {"op": "add", "p": dst, "s": len(b), "h": hashlib.sha256(b).hexdigest(), "t": int(time.time()), "meta": meta}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("list")
    s = sp.add_parser("read"); s.add_argument("--budget", type=float, default=150)
    sp.add_parser("plan")
    s = sp.add_parser("apply"); s.add_argument("--write", action="store_true")
    a = ap.parse_args()
    {"list": cmd_list, "read": cmd_read, "plan": cmd_plan, "apply": cmd_apply}[a.cmd](a)
