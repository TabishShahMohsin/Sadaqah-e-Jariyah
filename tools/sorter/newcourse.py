"""Courses (and programmes) the archive doesn't know yet, proposed by the sorter and approved by a person.

The sorter may place a file in a course folder that doesn't exist when the file itself shows the course (a syllabus,
a paper header, the course the contributor picked). It then attaches a proposal to the placement:

    {"title": "Descriptive Statistics", "codes": ["STBSMJ1001"], "semester": 1, "kind": "core",
     "programme": "bsc"}                                   # an existing programme id, or
     "new_programme": {"id": "bsc", "name": "Bachelor of Science (Hons.)", "short": "B.Sc.", "faculty": "Faculty of Science"}

check() turns it into a normalised record (or an error the agent can fix); register() writes approved records into
catalog/programmes.json, so the course shows on its programme page and later uploads find it like any other course.
Nothing here runs without a person approving the plan (sort_inbox.py apply / tools/admin.py)."""
import json
import os
import re

from . import util

ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
KINDS = ("core", "lab", "elective")


def split(course_path, rules):
    """(umbrella parts, branch folder path, term, course folder) of a course path, or None."""
    parts = course_path.split("/")
    k = rules.umbrella_depth(parts)
    if len(parts) != k + 3 or not k:
        return None
    return parts[:k], "/".join(parts[:k + 1]), parts[k + 1], parts[k + 2]


def programme_of_branch(archive, branch):
    for p in archive.pg.get("programmes", []):
        if p.get("branch") == branch:
            return p
    return None


def check(prop, course_path, archive, rules, pending=None):
    """Normalise one proposal for course_path. pending: proposals already accepted in this upload (path → record).
    Returns (record, None) or (None, error)."""
    if not isinstance(prop, dict):
        return None, "new_course must be an object"
    sp = split(course_path, rules)
    if not sp:
        return None, ("a new course goes in <Faculty>/<Programme>/<Sem N>/<CODE_Title> "
                      "(e.g. Faculty-of-Science/BSc/Sem1/STBSMJ1001_Descriptive-Statistics)")
    umb, branch, term, course = sp
    if not rules.is_course_name(course):
        return None, f"new course folder '{course}' must be CODE_Title (course code first, e.g. STBSMJ1001_Descriptive-Statistics)"
    if not rules.BRANCH_RE.match(branch.split("/")[-1]):
        return None, f"programme folder '{branch.split('/')[-1]}' must be words joined by hyphens, e.g. BSc or BCom"
    if not rules.TERM_RE.match(term):
        return None, f"'{term}' is not a semester folder (Sem1 … Sem8, Electives)"
    m = re.match(r"^Sem(\d+)$", term)
    sem = int(m.group(1)) if m else None
    title = util.clean_text(prop.get("title"), 100)
    if not title or len(title) < 3:
        title = course.split("_", 1)[1].replace("-", " ")
    codes = [c for c in course.split("_", 1)[0].split("-") if c]
    kind = prop.get("kind") if prop.get("kind") in KINDS else ("lab" if re.search(r"(?i)\blab", title) else "core")
    rec = {"path": course_path, "title": title, "codes": codes, "semester": sem, "kind": kind,
           "evidence": util.clean_text(prop.get("evidence"), 200) or ""}

    prog = programme_of_branch(archive, branch)
    if pending:                                              # a programme proposed earlier in the same upload
        for other in pending.values():
            if other.get("new_programme") and other["new_programme"]["branch"] == branch:
                prog = prog or {"id": other["new_programme"]["id"], "branch": branch, "_new": True}
    if prog:
        rec["programme"] = prog["id"]
        if prop.get("programme") and prop["programme"] != prog["id"]:
            return None, f"{branch} is programme '{prog['id']}', not '{prop['programme']}'"
        if prog.get("_new"):
            rec["new_programme"] = next(o["new_programme"] for o in pending.values()
                                        if o.get("new_programme") and o["new_programme"]["branch"] == branch)
        return rec, None
    if prop.get("programme") and prop["programme"] in {p["id"] for p in archive.pg.get("programmes", [])}:
        p = next(p for p in archive.pg["programmes"] if p["id"] == prop["programme"])
        return None, f"programme '{p['id']}' lives in {p['branch']}; put the course folder there"
    np = prop.get("new_programme")
    if not isinstance(np, dict):
        return None, (f"{branch} isn't a programme yet: add new_programme {{id, name, short}} (e.g. "
                      '{"id": "bsc", "name": "Bachelor of Science (Hons.)", "short": "B.Sc."}), or use an existing '
                      "programme's folder (programmes tool)")
    pid = str(np.get("id") or "").strip().lower()
    if not ID_RE.match(pid) or pid in {p["id"] for p in archive.pg.get("programmes", [])}:
        return None, f"new_programme.id must be a new short id like 'bsc' or 'bcom' (not '{pid}')"
    name = util.clean_text(np.get("name"), 80)
    for other in (pending or {}).values():                   # one programme, one folder: batches running side by side agree
        op = other.get("new_programme") or {}
        if op and op.get("branch") != branch and (op.get("id") == pid or (name and op.get("name", "").lower() == name.lower())):
            return None, (f"programme '{op['id']}' ({op['name']}) was already proposed in this upload with the folder "
                          f"{op['branch']}; put this course in {op['branch']}/<Sem N>/<CODE_Title> too")
    short = util.clean_text(np.get("short"), 20)
    if not name or not short:
        return None, "new_programme needs name (e.g. 'Bachelor of Commerce (Hons.)') and short (e.g. 'B.Com.')"
    rec["programme"] = pid
    rec["new_programme"] = {"id": pid, "name": name, "short": short, "branch": branch}
    if len(umb) == 1 and umb[0] not in rules.UMBRELLAS and umb[0] not in (archive.pg.get("umbrellas") or {}):
        rec["new_programme"]["faculty"] = (util.clean_text(np.get("faculty"), 80)
                                           or umb[0].replace("-", " ").replace(" and ", " & "))
    return rec, None


def proposals(items):
    """course path → record, from the placements of a plan (first one wins)."""
    out = {}
    for it in items:
        o = it.get("outcome") or {}
        nc = o.get("new_course")
        if o.get("action") == "place" and isinstance(nc, dict) and nc.get("path"):
            out.setdefault(nc["path"], nc)
    return out


def register(records, repo, rules=None):
    """Write approved records into catalog/programmes.json. Idempotent. Returns the list of what changed."""
    if not records:
        return []
    f = os.path.join(repo, "catalog", "programmes.json")
    raw = open(f, encoding="utf-8").read() if os.path.exists(f) else '{"programmes": [], "courses": {}, "labels": {}}'
    pg = json.loads(raw)
    pg.setdefault("programmes", [])
    pg.setdefault("courses", {})
    pg.setdefault("labels", {})
    changed = []
    for rec in records.values() if isinstance(records, dict) else records:
        np = rec.get("new_programme")
        prog = next((p for p in pg["programmes"] if p["id"] == rec["programme"]), None)
        if prog is None and np:
            short = np["short"]
            prog = {"id": np["id"], "degree": f"{short} ·", "name": np["name"], "short": short, "branch": np["branch"],
                    "semesters": {}, "official": [], "published": True,
                    "note": "Courses added from contributions so far; the full curriculum isn't in the archive yet."}
            pg["programmes"].append(prog)
            pg["labels"].setdefault(np["branch"].split("/")[-1], f"{short} · {np['name']}")
            if np.get("faculty"):
                pg.setdefault("umbrellas", {}).setdefault(np["branch"].split("/")[0], np["faculty"])
            changed.append(f"new programme {short} ({np['branch']})")
        if prog is None:
            raise ValueError(f"programme {rec['programme']} for {rec['path']} doesn't exist")
        if rec["path"] not in pg["courses"]:
            pg["courses"][rec["path"]] = {"title": rec["title"], "codes": rec["codes"], "be": [], "old": [],
                                          "progs": {prog["id"]: [rec["semester"]] if rec["semester"] else []},
                                          "kind": rec.get("kind") or "core"}
            changed.append(f"new course {rec['codes'][0] if rec['codes'] else ''} {rec['title']} → {prog['short'] if 'short' in prog else prog['id']}")
        if rec["semester"]:
            sems = prog.setdefault("semesters", {}).setdefault(str(rec["semester"]), [])
            if not any(x.get("p") == rec["path"] for x in sems):
                sems.append({"p": rec["path"], "c": rec["codes"][0] if rec["codes"] else ""})
    if changed:
        tmp = f + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(pg, indent=1, ensure_ascii=False) + ("\n" if raw.endswith("\n") else ""))
        os.replace(tmp, f)
    return changed
