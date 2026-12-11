"""Sort the AMU website scrape (_Inbox/AMU-Materials) with the normal sorter, one teacher at a time.

    python3 tools/sort_amu_scrape.py plan Architecture            prepare + decide every teacher of a department
    python3 tools/sort_amu_scrape.py plan Architecture --teacher "Mr. Sanjeev Maheshwari"
    python3 tools/sort_amu_scrape.py status Architecture          what each teacher's plan decided
    python3 tools/sort_amu_scrape.py apply Architecture           apply every decided plan (originals stay where they are)

What the scrape's structure adds: Faculty/<Department>/<Teacher>/ gives the credit (the teacher) and the department, and
Faculty/MANIFEST-faculty.json the source address of each file; both go to the sorter as notes. Files that look like
students' marks, attendance or result lists are held back before the sorter sees them (listed in held.json), and
files the site lists twice (sameAs in the manifest) are never sent twice.
Plans are named amu-<department>-<teacher> in .sej-cache/sort/, so the admin page and sort_inbox.py can see them too.
"""
import argparse, json, os, re, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRAPE = os.path.join(REPO, "_Inbox", "AMU-Materials", "Faculty")
SORT = os.path.join(REPO, ".sej-cache", "sort")
PY = sys.executable

# names that say a file is about students, not study material
PERSONAL_NAME = re.compile(r"(?i)sessional[\s_-]*marks|marks.{0,20}sessional|attendance|award\s*list|marks?\s*(list|sheet|statement)|"
                           r"(?<![a-z])results?(?![a-z])(?![\s_-]*(of|and)[\s_-]+(analysis|discussion))|roll\s*(no|list)|"
                           r"enrol+ment|faculty\s*no|merit\s*list|selected\s*candidates|internal\s*marks|grade\s*sheet")
# a page with many AMU faculty/enrolment numbers is a list of students
ID_RE = re.compile(r"\b\d{2}[A-Z]{3,6}\d{3}\b|\b[A-Z]{2}\d{4}\b|\bG[A-Z]\d{4}\b")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def personal(path):
    """Why this file looks like a list of students (or '' if it doesn't)."""
    name = os.path.basename(path)
    if PERSONAL_NAME.search(name):
        return f"name: {PERSONAL_NAME.search(name).group(0)}"
    if path.lower().endswith(".pdf"):
        try:
            import logging
            from pypdf import PdfReader
            logging.disable(logging.WARNING)       # pypdf's font warnings
            r = PdfReader(path, strict=False)
            text = " ".join((r.pages[i].extract_text() or "") for i in range(min(2, len(r.pages))))
            ids = set(ID_RE.findall(text))
            if len(ids) >= 8:
                return f"{len(ids)} enrolment/faculty numbers on its first pages"
            if re.search(r"(?i)\b(sessional|attendance)\b.{0,80}\b(marks|percentage|%)", text) and len(ids) >= 3:
                return "sessional marks or attendance with student numbers"
        except Exception:  # noqa: BLE001
            pass
    return ""


def manifest():
    m = json.load(open(os.path.join(SCRAPE, "MANIFEST-faculty.json")))
    return {os.path.join(os.path.dirname(SCRAPE), f["path"]): f for f in m["files"] if f.get("url")}


def teachers(dept, only=None):
    d = os.path.join(SCRAPE, dept)
    if not os.path.isdir(d):
        sys.exit(f"no department folder {d}")
    return [(t, os.path.join(d, t)) for t in sorted(os.listdir(d))
            if os.path.isdir(os.path.join(d, t)) and (not only or t == only)]


def run(*cmd):
    return subprocess.run([PY, *cmd], cwd=REPO, text=True, capture_output=True)


# a department's name as the programmes call it (Bio-chemistry (Life Sciences) -> Biochemistry …)
DEPT_SUBJECT = {"Statistics and Operations Research": "Statistics", "Bio-chemistry (Life Sciences)": "Biochemistry",
                "Applied Physics": "Materials Science", "Petroleum Studies": "Petroleum", "Computer Science": "Computer"}


def dept_context(dept):
    """What the sorter should know about this department: its programmes on the site and how its old material maps."""
    pg = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    subj = DEPT_SUBJECT.get(dept, dept).split()[0].lower()
    progs = [p for p in pg["programmes"] if p.get("published") and (subj in p["name"].lower() or subj in p["branch"].lower())]
    lines = "; ".join(f"{p['degree'].rstrip(' ·')} {p['name']} (programme id {p['id']}, folder {p['branch']}, "
                      f"{len(p['semesters'])} semesters)" for p in progs)
    short = [p for p in progs if p["degree"].startswith("M") and len(p["semesters"]) <= 2]
    old_pg = ("Today's " + ", ".join(p["degree"] + " " + p["name"] for p in short) + " is one year; for old two-year "
              "M.A./M.Sc. material (its semesters I-IV), use the M.Sc. course that teaches the same topic, else the 4th-year "
              "(Sem7 or Sem8) B.Sc. (Hons.) course that does (the fourth year took over the old M.Sc. first year), never a "
              "Sem1-Sem6 course unless no M.Sc. or 4th-year course teaches the topic: then the B.Sc. (Hons.) course that does, "
              "saying in the reason that it was old M.A./M.Sc. material. ") if short else ""
    return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none yet") + ". " + old_pg +
            "Rules for this collection: a file whose name or header says M.Sc./MSc/M.A./M.Phil goes to the postgraduate "
            "programme above (never an undergraduate course); B.Sc./BSc/B.A./UG goes to the undergraduate one (never a "
            "postgraduate course). Most files predate today's schemes: old B.Sc. was three years (semesters I-VI, CBCS) and "
            "old M.Sc. four semesters; place such a file in today's course that teaches the same topic (match the topic and "
            "unit, not the old semester number) and say which old course it was in the reason. If no current course covers "
            "the topic, or the level (UG/PG) is unclear, decide review. Published papers, book chapters, theses and the "
            "teacher's own research are rejected; marks, attendance and lists of students are rejected.")


def cmd_plan(a):
    man = manifest()
    for teacher, folder in teachers(a.dept, a.teacher):
        name = f"amu-{slug(a.dept)}-{slug(teacher)}" + (f"-p{a.part.split('/')[0]}" if a.part else "")
        files, held = [], []
        for dp, _, fns in os.walk(folder):
            for f in sorted(fns):
                if f.startswith("."):
                    continue
                p = os.path.join(dp, f)
                why = personal(p)
                (held.append({"file": os.path.relpath(p, REPO), "why": why}) if why else files.append(p))
        if a.part:                                   # a big folder is prepared in parts (each part is its own plan)
            k, n = map(int, a.part.split("/"))
            files = sorted(files)[(k - 1) * len(files) // n:k * len(files) // n]
            held = held if k == 1 else []
        os.makedirs(os.path.join(SORT, name), exist_ok=True)
        json.dump(held, open(os.path.join(SORT, name, "held.json"), "w"), ensure_ascii=False, indent=1)
        if not files:
            print(f"{name}: nothing to sort ({len(held)} held back)")
            continue
        urls = [man[p]["url"] for p in files if p in man][:3]
        note = (f"Study material that {teacher} (Department of {a.dept}, AMU) posted on their faculty profile on amu.ac.in"
                f"{' (e.g. ' + ', '.join(urls) + ')' if urls else ''}. File names are the labels the site shows. "
                "Older course codes (AR103, CO309 …) are listed as older codes of today's courses: find_courses finds them. "
                "Only place what is study material for an AMU course; notices, forms and outside competitions are rejected. "
                "The file names are the teacher's own labels and can be trusted: when the pages cannot be read (handwritten or "
                "image-only scans), place by the label — the course it names, at the level it names, in the unit it names "
                "when today's course teaches that topic in that unit, else Complete-Notes (a label that names the course but no unit, "
                "like 'Numerical Analysis notes part 4', goes to Complete-Notes) — instead of sending it to review.")
        note += " " + dept_context(a.dept)
        if a.note:
            note += " " + a.note
        r = run("tools/sort_inbox.py", "prepare", *files, "--name", name, "--credit", teacher, "--note", note, "--budget", str(a.budget))
        print((r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else name)
        if "PREPARED" in r.stdout or "prepared" in r.stdout:
            d = run("tools/sort_inbox.py", "decide", name)
            out = (d.stdout + d.stderr).strip().splitlines()
            print("  " + (out[-2] if len(out) > 1 else (out[-1] if out else "decided")))
            if os.path.isfile(os.path.join(SORT, name, "plan.json")):
                g = guard(name)
                if g:
                    print(f"  {g} placement(s) moved to review (postgraduate label, new course or low confidence)")
        if held:
            print(f"  held back {len(held)}: " + "; ".join(f"{os.path.basename(h['file'])} ({h['why']})" for h in held[:4]))


# a postgraduate label on a file (the site's own title) means a postgraduate course, never an undergraduate one
PG_LABEL = re.compile(r"(?i)\b(M\.?\s?Com|MBA|MHRM|MIRM|M\.?\s?Tech|M\.?\s?Arch|M\.?\s?Sc|M\.?\s?A\b|M\.?\s?Phil|Ph\.?\s?D|"
                      r"Master\s+of|PG\s+Diploma|M\.?\s?Planning)")
UG_PROGS = ("/BCom/", "/BBA/", "/BArch/", "/BTech-and-BE/", "/BCA/", "/BSc", "/BSc-")
PG_PROGS = ("/MSc-", "/MTech/", "/MArch/", "/MPlan/", "/MCA/")
UG_LABEL = re.compile(r"(?i)\b(B\.?\s?Sc|B\.?\s?A\b|B\.?\s?Tech|B\.?\s?Com|BBA|BCA|B\.?\s?Arch|under\s?graduate)")


def own_folder(path, dept):
    """Is this path inside one of the department's own programme folders (by subject)?"""
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    subj = DEPT_SUBJECT.get(dept, dept).split()[0].lower()
    own = [p["branch"] + "/" for p in pgj["programmes"] if subj in p["name"].lower() or subj in p["branch"].lower()]
    return not own or path.startswith(tuple(own))


def guard(name):
    """Hold back the sorter's riskier placements for this collection: a postgraduate-labelled file put in an
    undergraduate course, any new course (codes must come from an official curriculum), and low-confidence picks."""
    path = os.path.join(SORT, name, "plan.json")
    plan = json.load(open(path))
    m = re.match(r"amu-(.+?)-(?:dr|prof|mr|ms|mrs)-", name)
    dept = next((d for d in os.listdir(SCRAPE) if m and slug(d) == m.group(1)), None)
    n = 0
    for it in plan["items"]:
        o = it.get("outcome") or {}
        if o.get("action") != "place":
            continue
        tidy(o)
        why = ""
        if o.get("new_course"):
            why = "a new course: for the AMU scrape, courses come only from official curricula"
        elif PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in UG_PROGS) and not FOURTH_YEAR.search(o.get("path", "")) \
                and not only_one_year_pg(o.get("path", "")):
            why = f"labelled '{PG_LABEL.search(it['name']).group(0)}' (a postgraduate course) but placed in an undergraduate one"
        elif UG_LABEL.search(it["name"]) and not PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in PG_PROGS):
            why = f"labelled '{UG_LABEL.search(it['name']).group(0)}' (an undergraduate course) but placed in a postgraduate one"
        elif dept and not own_folder(o.get("path", ""), dept):
            why = "placed outside this department's programmes"
        elif (o.get("confidence") or 1) < 0.5:
            why = f"low confidence ({o.get('confidence')})"
        if why:
            it["outcome"] = {"action": "review", "auto": True, "reason": "held by sort_amu_scrape: " + why,
                             "suggestion": o.get("path"), "was": o}
            n += 1
    if True:
        json.dump(plan, open(path, "w"), ensure_ascii=False, indent=1)
    return n


LAB_COURSE = re.compile(r"/[A-Z]{2,6}\d*[A-Z]{0,2}\dP\d{2}[A-Z]?_|/[^/]*_(LAB|Lab|Practical)[^/]*/")


FOURTH_YEAR = re.compile(r"/[A-Z]{4,8}[78][0-9A-Z]\d{2}[A-Z]?_")   # a 4th-year (Sem7/Sem8) course: old M.Sc. year one


def only_one_year_pg(path):
    """True when the subject of this undergraduate course has only a one-year M.Sc. today, so old two-year M.A./M.Sc.
    material whose topic no M.Sc. or 4th-year course teaches may go to the B.Sc. course that teaches it."""
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    m = re.match(r"[^/]+/B(?:Sc|A)-([^/]+)/", path)
    pgs = [p for p in pgj["programmes"] if m and re.search(r"/M(?:Sc|A)-" + re.escape(m.group(1)) + "$", p["branch"])]
    return bool(pgs) and all(len(p["semesters"]) <= 2 for p in pgs)


def tidy(o):
    """Path fixes the model often misses: a converted file's old extension left in its name ('x.pptx.pdf'), and unit
    folders inside a lab course (labs use Manuals and Records)."""
    p = o.get("path") or ""
    p = re.sub(r"\.(pptx?|docx?|odp|key)(?=\.[a-z0-9]+$)", "", p, flags=re.I)
    if LAB_COURSE.search(p):
        p = re.sub(r"/(Unit-\d|Complete-Notes)/", "/Manuals/", p)
    o["path"] = p


def plans(dept):
    pre = f"amu-{slug(dept)}-"
    return sorted(n for n in os.listdir(SORT) if n.startswith(pre) and os.path.isfile(os.path.join(SORT, n, "plan.json")))


def cmd_status(a):
    for n in plans(a.dept):
        p = json.load(open(os.path.join(SORT, n, "plan.json")))
        print(f"== {n}" + ("  (applied)" if os.path.exists(os.path.join(SORT, n, "applied.json")) else ""))
        for it in p["items"]:
            if it.get("parent"):
                continue
            o = it.get("outcome") or {}
            where = (o.get("path") or o.get("target") or "").split("/", 2)[-1]
            print(f"  {it['name'][:44]:44} {o.get('action', '?'):9} {where[:80]}  {(o.get('reason') or '')[:70]}")


def verify(it, o, course, text, S, dept, pgj):
    """Second opinion on one doubtful placement: the file's first pages, the chosen course's syllabus and the other
    courses whose syllabus teaches the topic go to the model, which keeps, moves or sends it to review."""
    from sorter import llm
    pages = " ".join(it.get("page_texts") or [])[:1800]
    topic = os.path.splitext(it["name"])[0] + " " + pages[:200]
    subj = DEPT_SUBJECT.get(dept, dept).split()[0].lower()
    own = tuple(p["branch"] + "/" for p in pgj["programmes"] if p.get("published") and (subj in p["name"].lower() or subj in p["branch"].lower()))
    found = [r for r in S.find(re.sub(r"[^A-Za-z ]", " ", topic)[:120], limit=20) if r["course"] != course]
    alts = ([r for r in found if r["course"].startswith(own)] if own else found)[:5]       # the department's own courses
    alt_txt = "\n".join(f"- {r['course']} ({r['unit']}): {S.text(r['course'])[:500]}" for r in alts)
    prompt = (f"A file from the AMU Department of {dept} was placed in a course. Check it.\nFILE NAME: {it['name']}\n"
              f"FIRST PAGES: {pages}\n\nCHOSEN: {o['path']}\nITS SYLLABUS: {text[:1800]}\n\nOTHER COURSES THAT MAY TEACH IT:\n{alt_txt}\n\n"
              "Answer JSON only: {\"kind\": \"study\"|\"other\", \"verdict\": \"keep\"|\"move\", \"course\": \"exact course path "
              "if move\", \"unit\": \"Unit-N or null\", \"why\": \"short\"}.\n"
              "kind: study if the pages teach any topic of this subject (notes, slides, handouts, excerpts, problems) — whether or "
              "not the chosen syllabus lists it; other only for letters, notices, forms, timetables or another subject.\n"
              "verdict: syllabi are short summaries, so a sub-topic, method or worked example of a listed topic counts as taught "
              "(U-Pb dating is part of an isotope geochemistry course even if only 'radiometric dating' is listed). keep if the "
              "chosen course is a reasonable home; move only if one of the listed courses clearly fits much better.")
    try:
        r = llm.client()({"max_tokens": 400, "messages": [{"role": "user", "content": prompt}]})
        j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
    except Exception:  # noqa: BLE001
        return None
    v, why = j.get("verdict"), (j.get("why") or "")[:200]
    if j.get("kind") == "other":
        it["outcome"] = {"action": "review", "auto": True, "suggestion": o.get("path"), "was": o,
                         "reason": "second look: not study material of this course: " + why}
        return "review"
    lvl = level_of(pgj)
    if v == "move" and j.get("course") in {x["course"] for x in alts} and lvl(j["course"]) == lvl(course):
        rest = o["path"][len(course):]
        if j.get("unit") and re.match(r"Unit-\d$", j["unit"]):
            rest = re.sub(r"^/(Unit-\d|Complete-Notes)/", f"/{j['unit']}/", rest)
        o["path"] = j["course"] + rest
        o.setdefault("flags", []).append("second opinion: moved from " + course)
        o["reason"] = (o.get("reason") or "") + f" [moved on a second look: {why}]"
        return "moved to " + j["course"].split("/")[-1]
    o.setdefault("flags", []).append("second opinion: kept" + ("" if v == "keep" else f" (suggested {v} {j.get('course') or ''})"))
    return "kept"


def level_of(pgj):
    """UG or PG for a course path, from the degree of the programme whose folder holds it."""
    deg = {p["branch"]: p.get("degree", "") for p in pgj["programmes"]}
    def lvl(path):
        b = max((b for b in deg if path.startswith(b + "/")), key=len, default="")
        d = deg.get(b, "") or path
        return "PG" if re.match(r"(?i)m\.?\s?(sc|tech|arch|plan|a\b|com|ba)|pg", d) else "UG"
    return lvl


def cmd_check(a):
    """An independent look at every placement: does the target course's syllabus mention the file's topic? Placements
    whose topic words barely appear in the syllabus are listed for a person (they are not changed)."""
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import sej as _sej
    from sorter import syllabi as _syl
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    st = _sej.load_state()
    S = _syl.Syllabi(REPO, st, set(pgj["courses"]) | set(_sej.courses(st)))
    stop = set("notes lecture lectures slides unit part study material semester sem pdf ppt pptx class topic chapter "
               "introduction basic basics and the of in for to with by from msc bsc".split())
    total = weak = 0
    changed = {}
    for n in plans(a.dept):
        p = json.load(open(os.path.join(SORT, n, "plan.json")))
        for it in p["items"]:
            o = it.get("outcome") or {}
            if o.get("action") != "place":
                continue
            course = "/".join(o["path"].split("/")[:4 if "/MTech/" in o["path"] or "/BTech-and-BE/" in o["path"] else 3]) 
            course = next((c for c in S.by_course if o["path"].startswith(c + "/")), course)
            text = S.text(course).lower()
            if not text:
                continue
            label = os.path.splitext(it["name"])[0] + " " + os.path.basename(o["path"]) + " " + " ".join((it.get("page_texts") or [])[:1])[:300]
            ws = {w for w in re.findall(r"[a-z]{4,}", label.lower()) if w not in stop}
            if not ws:
                continue
            total += 1
            share = sum(1 for w in ws if w in text) / len(ws)
            if share < 0.34:
                weak += 1
                seen = any(f.startswith("second opinion") for f in o.get("flags") or [])
                # a file of a series (same label start) placed with its siblings, or one whose label names the course,
                # stays: the teacher's labels are better evidence than a summary syllabus
                pre = re.sub(r"[^a-z]+", " ", it["name"].lower())[:22]
                sibs = sum(1 for x in p["items"] if x is not it and re.sub(r"[^a-z]+", " ", x["name"].lower())[:22] == pre
                           and ((x.get("outcome") or {}).get("path") or "").startswith(course + "/"))
                tw = [w for w in re.findall(r"[a-z]{4,}", course.split("/")[-1].split("_", 1)[-1].lower()) if w not in stop]
                named = tw and sum(w in it["name"].lower() for w in tw) / len(tw) >= 0.6
                if not seen and (sibs >= 2 or named):
                    seen = True
                    o.setdefault("flags", []).append("second opinion: kept (series or named in the label)")
                    changed[n] = p
                verdict = verify(it, o, course, text, S, a.dept, pgj) if a.fix and not seen else ("seen" if seen else None)
                if verdict and verdict != "seen":
                    changed[n] = p
                print(f"  ? {n[len('amu-'):][:28]:28} {it['name'][:42]:42} -> {course.split('/')[-1][:40]} ({share:.0%})"
                      + (f"  => {verdict}" if verdict else ""))
        if n in changed:
            json.dump(changed[n], open(os.path.join(SORT, n, "plan.json"), "w"), ensure_ascii=False, indent=1)
    S.save()
    print(f"{total} placements checked against their course syllabus; {weak} with little topic overlap (listed above)")


def cmd_apply(a):
    for n in plans(a.dept):
        if os.path.exists(os.path.join(SORT, n, "applied.json")):
            continue
        guard(n)
        r = run("tools/sort_inbox.py", "apply", n, "--leave-originals")
        out = (r.stdout + r.stderr).strip().splitlines()
        print(f"{n}: {out[-1] if out else r.returncode}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("plan"); s.add_argument("dept"); s.add_argument("--teacher"); s.add_argument("--note")
    s.add_argument("--budget", type=int, default=150)
    s.add_argument("--part", help="k/n: prepare only the k-th of n slices of the teacher's files")
    s = sp.add_parser("status"); s.add_argument("dept")
    s = sp.add_parser("apply"); s.add_argument("dept")
    s = sp.add_parser("guard"); s.add_argument("dept")
    s = sp.add_parser("check"); s.add_argument("dept"); s.add_argument("--fix", action="store_true", help="ask for a second opinion on doubtful placements")
    a = ap.parse_args()
    {"plan": cmd_plan, "status": cmd_status, "apply": cmd_apply, "check": cmd_check,
     "guard": lambda a: [print(n, guard(n)) for n in plans(a.dept)]}[a.cmd](a)


if __name__ == "__main__":
    main()
