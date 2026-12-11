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
PERSONAL_NAME = re.compile(r"(?i)sessional|attendance|award\s*list|marks?\s*(list|sheet|statement)|result|roll\s*(no|list)|"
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


def cmd_plan(a):
    man = manifest()
    for teacher, folder in teachers(a.dept, a.teacher):
        name = f"amu-{slug(a.dept)}-{slug(teacher)}"
        files, held = [], []
        for dp, _, fns in os.walk(folder):
            for f in sorted(fns):
                if f.startswith("."):
                    continue
                p = os.path.join(dp, f)
                why = personal(p)
                (held.append({"file": os.path.relpath(p, REPO), "why": why}) if why else files.append(p))
        os.makedirs(os.path.join(SORT, name), exist_ok=True)
        json.dump(held, open(os.path.join(SORT, name, "held.json"), "w"), ensure_ascii=False, indent=1)
        if not files:
            print(f"{name}: nothing to sort ({len(held)} held back)")
            continue
        urls = [man[p]["url"] for p in files if p in man][:3]
        note = (f"Study material that {teacher} (Department of {a.dept}, AMU) posted on their faculty profile on amu.ac.in"
                f"{' (e.g. ' + ', '.join(urls) + ')' if urls else ''}. File names are the labels the site shows. "
                "Older course codes (AR103, CO309 …) are listed as older codes of today's courses: find_courses finds them. "
                "Only place what is study material for an AMU course; notices, forms and outside competitions are rejected.")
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
UG_PROGS = ("/BCom/", "/BBA/", "/BArch/", "/BTech-and-BE/", "/BCA/", "/BSc/")


def guard(name):
    """Hold back the sorter's riskier placements for this collection: a postgraduate-labelled file put in an
    undergraduate course, any new course (codes must come from an official curriculum), and low-confidence picks."""
    path = os.path.join(SORT, name, "plan.json")
    plan = json.load(open(path))
    n = 0
    for it in plan["items"]:
        o = it.get("outcome") or {}
        if o.get("action") != "place":
            continue
        why = ""
        if o.get("new_course"):
            why = "a new course: for the AMU scrape, courses come only from official curricula"
        elif PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in UG_PROGS):
            why = f"labelled '{PG_LABEL.search(it['name']).group(0)}' (a postgraduate course) but placed in an undergraduate one"
        elif (o.get("confidence") or 1) < 0.5:
            why = f"low confidence ({o.get('confidence')})"
        if why:
            it["outcome"] = {"action": "review", "auto": True, "reason": "held by sort_amu_scrape: " + why,
                             "suggestion": o.get("path"), "was": o}
            n += 1
    if n:
        json.dump(plan, open(path, "w"), ensure_ascii=False, indent=1)
    return n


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
    s = sp.add_parser("status"); s.add_argument("dept")
    s = sp.add_parser("apply"); s.add_argument("dept")
    s = sp.add_parser("guard"); s.add_argument("dept")
    a = ap.parse_args()
    {"plan": cmd_plan, "status": cmd_status, "apply": cmd_apply,
     "guard": lambda a: [print(n, guard(n)) for n in plans(a.dept)]}[a.cmd](a)


if __name__ == "__main__":
    main()
