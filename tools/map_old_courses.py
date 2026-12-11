#!/usr/bin/env python3
"""Find today's course for every old-scheme course kept under …/_Old-Syllabus-Subjects/ (and the library's unsorted
papers), so their material can be carried over with tools/migrate_course.py.

    python3 tools/map_old_courses.py match [--budget S]   # title match, then the AI for the unclear ones (resumable)
    python3 tools/map_old_courses.py verify [--budget S]  # a second, stricter AI look at every AI pick
    python3 tools/map_old_courses.py report               # what maps where, and what stays
    python3 tools/map_old_courses.py plan OUT.json        # a migrate_course.py plan of the confident matches

The successor is looked for in this order: a course of the same level (UG/PG) in the same department, then the same
level anywhere, then the other level (an old M.Tech/M.Sc. course with no PG successor goes to the 4th-year or final
undergraduate course that teaches it). Old courses whose papers were posted in the wrong library folder (a Civil
paper in the Biomedical file) are matched on their own code and title, not on where they were found."""
import argparse, difflib, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sej  # noqa: E402

CACHE = os.path.join(sej.REPO, ".sej-cache", "old-course-map.json")
STOPW = set("and of the in for to a an with using i ii iii iv engg".split())
LAB = re.compile(r"(?i)\blab|laborator|practical|workshop|drawing|project|seminar|dissertation|training|viva")


def words(t):
    return [w for w in re.findall(r"[a-z0-9]+", t.lower().replace("&", " and ")) if w not in STOPW]


def sim(a, b):
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    j = len(set(wa) & set(wb)) / len(set(wa) | set(wb))
    return max(j, difflib.SequenceMatcher(None, " ".join(wa), " ".join(wb)).ratio() * 0.95)


def level_of(pg):
    deg = {p["id"]: p.get("degree", "") for p in pg["programmes"]}
    return lambda progs: "PG" if any(re.match(r"(?i)m\.?\s?(sc|tech|arch|plan|com|ba|ca)|master", deg.get(i, "")) for i in progs) else "UG"


def dept(code):
    return re.match(r"[A-Z]+", code).group(0)[:2] if re.match(r"[A-Z]", code or "") else ""


def load():
    st = sej.load_state()
    pg = json.load(open(os.path.join(sej.REPO, "catalog", "programmes.json")))
    lvl = level_of(pg)
    pubs = {p["id"] for p in pg["programmes"] if p.get("published")}
    cur = []
    for k, v in pg["courses"].items():
        progs = [i for i in v.get("progs", {}) if i in pubs]
        if progs and "/_Old-Syllabus-Subjects/" not in k:
            cur.append({"p": k, "title": v["title"], "code": (v.get("codes") or [""])[0], "level": lvl(progs),
                        "branch": k.rsplit("/", 2)[0]})
    listed = {it["p"] for p in pg["programmes"] if p.get("published") for v in p["semesters"].values() for it in v}
    old = {}
    for p in st:
        m = re.match(r"(.+?/_Old-Syllabus-Subjects/([^/]+))/", p)
        if m and m.group(1) not in listed:
            o = old.setdefault(m.group(1), {"n": 0, "folder": m.group(2)})
            o["n"] += 1
    for o, v in old.items():
        code, _, t = v["folder"].partition("_")
        v["code"], v["title"] = code, t.replace("-", " ")
        root = o.split("/_Old-Syllabus-Subjects/")[0]
        v["level"] = "PG" if re.search(r"/(MTech|MArch|MPlan|MSc-|MCA|MCom|MBA)", root) else "UG"
        v["branch"] = root
    return st, pg, cur, old


def faculty(path):
    return path.split("/")[0]


def candidates(o, cur, k=10):
    """Today's courses that could have replaced an old one: same kind (lab or theory), never a PG course for an old
    UG one, and inside the old course's faculty unless nothing there comes close."""
    lab = bool(LAB.search(o["title"]))
    pool = [c for c in cur if bool(LAB.search(c["title"])) == lab and not (o["level"] == "UG" and c["level"] == "PG")]
    sc = []
    for c in pool:
        s = sim(o["title"], c["title"])
        if c["level"] == o["level"]:
            s += 0.05
        if dept(c["code"]) and dept(c["code"]) == dept(o["code"]):
            s += 0.05
        if c["branch"] == o["branch"] or c["branch"].startswith(o["branch"]):
            s += 0.03
        sc.append((s, c))
    inside = [x for x in sc if faculty(x[1]["p"]) == faculty(o["branch"])]
    if inside and max(x[0] for x in inside) >= 0.6:
        sc = inside
    sc.sort(key=lambda x: -x[0])
    return sc[:k]


def ask(o, cands, syl):
    from sorter import llm
    lines = "\n".join(f"{i + 1}. {c['p']} — {c['title']} [{c['level']}]" for i, (_, c) in enumerate(cands))
    prompt = (f"An AMU course from an older scheme: code {o['code']}, title '{o['title']}', level {o['level']}, "
              f"found under {o['branch']}.\n" + (f"Its old syllabus begins: {syl[:900]}\n" if syl else "") +
              f"\nToday's courses that may have replaced it:\n{lines}\n\n"
              "When a scheme changes, the department's notes and papers pass to the new course that teaches the same "
              "subject. Which listed course is the successor: the one that teaches the SAME subject (not a related area, "
              "not a lab for a theory course, not a broader or different course that merely shares a word)? Prefer the "
              "same level and department; an old PG course with no PG successor may go to the undergraduate course that "
              "teaches it. The papers may have been filed under the wrong programme, so judge by the old code and title. "
              "If none teaches the same subject, answer 0: the material then stays as an old course. Answer JSON only: "
              "{\"pick\": <number or 0 if none teaches the same subject>, \"why\": \"short\"}")
    for _ in range(3):
        try:
            r = llm.client()({"max_tokens": 200, "messages": [{"role": "user", "content": prompt}]})
            j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
            n = int(j.get("pick") or 0)
            return (cands[n - 1][1]["p"] if 1 <= n <= len(cands) else None), (j.get("why") or "")[:200]
        except Exception:  # noqa: BLE001
            time.sleep(2)
    return "?", "no answer"


def verify(o, new, cur_title, syl_old, syl_new):
    """A second, stricter look at an AI pick: do the two courses teach the same subject?"""
    from sorter import llm
    prompt = (f"OLD COURSE: {o['code']} '{o['title']}' ({o['level']})\n" + (f"Old syllabus: {syl_old[:1200]}\n" if syl_old else "") +
              f"\nNEW COURSE: {new} '{cur_title}'\n" + (f"New syllabus: {syl_new[:1200]}\n" if syl_new else "") +
              "\nWould a department hand the old course's notes and question papers to the new course because it teaches "
              "the same subject (most topics in common)? A course that only shares a word, a lab paired with a theory "
              "course, or a different specialisation is NO. Answer JSON only: {\"same\": true|false, \"why\": \"short\"}")
    for _ in range(3):
        try:
            r = llm.client()({"max_tokens": 150, "messages": [{"role": "user", "content": prompt}]})
            j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
            return bool(j.get("same")), (j.get("why") or "")[:200]
        except Exception:  # noqa: BLE001
            time.sleep(2)
    return None, "no answer"


def cmd_verify(a):
    st, pg, cur, old = load()
    from sorter import syllabi
    S = syllabi.Syllabi(sej.REPO, st, set(old) | set(pg["courses"]))
    res = json.load(open(CACHE))
    titles = {c["p"]: c["title"] for c in cur}
    todo = [(o, r) for o, r in res.items() if o in old and r["how"] == "ai" and r["to"] not in (None, "?")
            and "checked" not in r]
    t0 = time.time()
    def one(x):
        o, r = x
        if time.time() - t0 > a.budget:
            return o, None
        return o, verify(old[o], r["to"], titles.get(r["to"], ""), S.text(o), S.text(r["to"]))
    with ThreadPoolExecutor(8) as ex:
        for o, v in ex.map(one, todo):
            if v and v[0] is not None:
                res[o]["checked"] = v[0]
                res[o]["check_why"] = v[1]
                if not v[0]:
                    res[o]["rejected"], res[o]["to"] = res[o]["to"], None
    S.save()
    json.dump(res, open(CACHE, "w"), indent=1, ensure_ascii=False)
    print(sum(1 for o, r in res.items() if r.get("checked") is True), "confirmed,",
          sum(1 for r in res.values() if r.get("checked") is False), "rejected,",
          sum(1 for o, r in res.items() if o in old and r["how"] == "ai" and r["to"] not in (None, "?") and "checked" not in r), "left")


def cmd_match(a):
    st, pg, cur, old = load()
    from sorter import syllabi
    S = syllabi.Syllabi(sej.REPO, st, set(old))
    res = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    todo = []
    for o, v in old.items():
        if o in res and res[o].get("to") != "?":
            continue
        cands = candidates(v, cur)
        best, c = cands[0]
        if best >= 0.95 and c["level"] == v["level"]:
            res[o] = {"to": c["p"], "how": "title", "score": round(best, 2)}
        else:
            todo.append((o, v, cands, S.text(o)))
    print(f"{len(old)} old courses: {sum(1 for r in res.values() if r['how'] == 'title')} by title, {len(todo)} to ask")
    t0 = time.time()
    def one(x):
        o, v, cands, syl = x
        if time.time() - t0 > a.budget:
            return o, None
        to, why = ask(v, cands, syl)
        return o, {"to": to, "how": "ai", "why": why, "score": round(cands[0][0], 2)}
    with ThreadPoolExecutor(8) as ex:
        for o, r in ex.map(one, todo):
            if r:
                res[o] = r
    S.save()
    json.dump(res, open(CACHE, "w"), indent=1, ensure_ascii=False)
    print(f"{len(res)}/{len(old)} decided")


def cmd_report(a):
    st, pg, cur, old = load()
    res = json.load(open(CACHE))
    n = {"title": 0, "ai": 0, "none": 0}
    for o, v in sorted(old.items(), key=lambda x: -x[1]["n"]):
        r = res.get(o)
        if not r:
            continue
        k = "none" if not r["to"] or r["to"] == "?" else r["how"]
        n[k] += v["n"]
        if a.verbose or k == "ai":
            print(f"{v['n']:4} {o.split('/', 2)[-1][:70]:70} -> {(r['to'] or '—').split('/', 2)[-1][:70]}  {r.get('why', '')[:80]}")
    print("files:", n)


def cmd_plan(a):
    res = json.load(open(CACHE))
    st, pg, cur, old = load()
    titles = {c["p"]: c["title"] for c in cur}
    def ok(o, r):
        if not r["to"] or r["to"] == "?":
            return False
        if r["how"] == "title":
            return True
        # an AI pick needs both looks to agree, and the same department (code prefix) unless the titles are near-equal
        new_code = os.path.basename(r["to"]).split("_")[0]
        return r.get("checked") is True and (dept(new_code) == dept(old[o]["code"]) or sim(old[o]["title"], titles.get(r["to"], "")) >= 0.8)
    m = {o: r["to"] for o, r in res.items() if o in old and ok(o, r)}
    json.dump({"tag": "old-courses-to-current", "drop": [], "map": m,
               "note": "Old-scheme courses (…/_Old-Syllabus-Subjects) carried into today's course on the same subject, "
                       "as the departments do when a scheme changes (tools/map_old_courses.py)."},
              open(a.out, "w"), indent=1, ensure_ascii=False)
    print(len(m), "courses in", a.out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("match"); s.add_argument("--budget", type=float, default=150)
    s = sp.add_parser("verify"); s.add_argument("--budget", type=float, default=150)
    s = sp.add_parser("report"); s.add_argument("-v", "--verbose", action="store_true")
    s = sp.add_parser("plan"); s.add_argument("out")
    a = ap.parse_args()
    {"match": cmd_match, "verify": cmd_verify, "report": cmd_report, "plan": cmd_plan}[a.cmd](a)
