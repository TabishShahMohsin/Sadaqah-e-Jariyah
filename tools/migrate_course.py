#!/usr/bin/env python3
"""Carry an old course's material into today's course, the way a department does when a scheme changes: notes,
papers and syllabi move over with as few changes as possible.

    python3 tools/migrate_course.py PLAN.json            # dry run: what would move where
    python3 tools/migrate_course.py PLAN.json --write    # one catalog change set + catalog/programmes.json + disk
    python3 tools/migrate_course.py --disk CHANGE.json    # redo the disk moves of a written change set

PLAN.json: {"tag": "bca-new-scheme", "note": "...", "drop": ["bsc-ca"],
            "map": {"<old course path>": "<new course path>", ...}}
A new course path may be any folder that rules.py accepts (another programme's course, or
<branch>/_Old-Syllabus-Subjects/<course> when nothing today teaches it).

How each file is carried over:
- Syllabus/ : stays a syllabus, named <OLD-CODE>_Old-Syllabus_… so today's syllabus is still the first one.
- PYQs-and-Assignments/ : the paper keeps its name, with the old course code added ([_<old-code>], CONVENTIONS §2).
- Unit-N/, Complete-Notes/ : the unit of today's course whose syllabus text best matches the file's topic; if
  no unit clearly matches, Complete-Notes. In a lab course, Manuals.
- Books-and-Resources/, Manuals/, Records/ : unchanged.
programmes.json: the old codes are recorded on today's course ("old"), the old programmes and courses are dropped,
and "moved" maps each old course folder to its new one (the site sends old addresses there)."""
import json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sej, rules  # noqa: E402
from sorter import syllabi  # noqa: E402

REPO = sej.REPO
STOP = set("notes note lecture lectures slides slide unit part class pdf ppt pptx doc docx jpg jpeg png page chapter "
           "and the of in for to with by from on a an introduction intro basics basic complete material study sem "
           "semester mid end sessional assignment".split())
ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6}


def code_of(course):
    return os.path.basename(course).split("_", 1)[0]


def hyphen(code):
    m = re.match(r"([A-Z]+)(.*)", code)
    return f"{m.group(1)}-{m.group(2)}" if m and m.group(2) else code


def units(text):
    """The syllabus split into its units: {1: 'text of unit I', …}."""
    out, parts = {}, re.split(r"(?i)\bunit[\s\-–:]*([ivx]+|\d)\b", text)
    for k in range(1, len(parts) - 1, 2):
        n = ROMAN.get(parts[k].lower()) or (int(parts[k]) if parts[k].isdigit() else None)
        if n and 1 <= n <= 5:
            out[n] = out.get(n, "") + " " + parts[k + 1].lower()
    return out


def best_unit(name, us, was=None):
    """Keep the file's old unit unless today's syllabus clearly teaches its topic in another unit."""
    ws = [w for w in re.findall(r"[a-z]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower()) if w not in STOP]
    keep = was if was in us else None
    if not ws or not us:
        return keep
    score = {n: sum(1 for w in ws if w in t) / len(ws) for n, t in us.items()}
    top = sorted(score.items(), key=lambda x: -x[1])
    if top[0][1] >= 0.5 and (len(top) == 1 or top[0][1] > top[1][1]) and top[0][1] > score.get(keep, 0):
        return top[0][0]
    return keep


def is_lab(course):
    return bool(re.search(r"\d[A-Z]?P\d|P\d\d?_|_Lab|Laboratory|Practical", os.path.basename(course)))


def main():
    plan = json.load(open(sys.argv[1]))
    write = "--write" in sys.argv
    st = sej.load_state()
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    S = syllabi.Syllabi(REPO, st, set(pgj["courses"]) | set(sej.courses(st)))
    taken = set(st)
    ops, report = [], {}
    for old, new in plan["map"].items():
        oc = code_of(old)
        us = units(S.text(new)) if not new.split("/")[-2].startswith("_Old") else {}
        lab = is_lab(new)
        n = 0
        for p in sorted(x for x in st if x.startswith(old + "/")):
            rest = p[len(old) + 1:]
            sec, _, tail = rest.partition("/")
            if not tail:
                sec, tail = "Complete-Notes", rest
            base, ext = os.path.splitext(tail)
            if sec == "Syllabus":
                base = re.sub(r"(?i)^" + re.escape(hyphen(oc)).replace("\\-", "-?") + r"[_-]Syllabus", oc + "_Old-Syllabus", base)
                if not base.startswith(oc):
                    base = f"{oc}_Old-Syllabus_{base}"
            elif sec == "PYQs-and-Assignments":
                if oc not in base.replace("-", "") and "/" not in tail:
                    base = f"{base}_{hyphen(oc)}"
            elif re.match(r"Unit-\d$|Complete-Notes$", sec):
                if lab:
                    sec = "Manuals"
                elif "/" not in tail:
                    m = re.match(r"Unit-(\d)$", sec)
                    u = best_unit(base, us, int(m.group(1)) if m else None)
                    sec = f"Unit-{u}" if u else ("Complete-Notes" if us else sec)
            elif sec not in rules.SECTIONS:
                tail, sec = rest, "Complete-Notes"
                base, ext = os.path.splitext(tail)
            dst = f"{new}/{sec}/{base}{ext}"
            k = 2
            while dst in taken:
                dst = f"{new}/{sec}/{base}_{k}{ext}"
                k += 1
            taken.add(dst)
            ops.append({"op": "move", "from": p, "to": dst})
            n += 1
            if "-v" in sys.argv:
                print(f"  {p[len(old):]:70} -> {dst[len(new):]}")
        report[old] = (new, n)
    for old, (new, n) in report.items():
        print(f"{n:4}  {old.split('/', 2)[-1]}  ->  {new.split('/', 2)[-1]}")
    print(f"{len(ops)} files to move")
    if not write:
        S.save()
        return
    # programmes.json: old codes on today's courses, drop the old programmes and courses, remember the moves
    moved = pgj.setdefault("moved", {})
    for old, new in plan["map"].items():
        oc = pgj["courses"].pop(old, None) or {}
        nc = pgj["courses"].get(new)
        if nc is not None:
            codes = set(nc.get("old", []))
            for c in [code_of(old)] + oc.get("codes", []) + oc.get("old", []):
                if c and c not in nc.get("codes", []) and hyphen(c) not in codes and c not in codes:
                    nc.setdefault("old", []).append(hyphen(c))
        moved[old] = new
    drop = set(plan.get("drop", []))
    pgj["programmes"] = [p for p in pgj["programmes"] if p["id"] not in drop]
    for c in pgj["courses"].values():
        for d in drop:
            c.get("progs", {}).pop(d, None)
    for old in list(moved):                      # chains: a → b, b → c becomes a → c
        while moved[old] in moved and moved[moved[old]] != old:
            moved[old] = moved[moved[old]]
    json.dump(pgj, open(os.path.join(REPO, "catalog", "programmes.json"), "w"), ensure_ascii=False, indent=1)
    open(os.path.join(REPO, "catalog", "programmes.json"), "a").write("\n")
    if ops:
        print(sej.write_change(ops, {"kind": "reorganise", "by": "maintainer", "note": plan.get("note", "")}, plan["tag"]))
        print(move_on_disk(ops), "files moved on disk")
    S.save()


def move_on_disk(ops):
    """Make the files on disk match the change set (missing sources are left alone: they may live only on HF)."""
    moved = 0
    for op in ops:
        src, dst = os.path.join(REPO, op["from"]), os.path.join(REPO, op["to"])
        if os.path.exists(src) and not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(src, dst)
            moved += 1
            d = os.path.dirname(src)
            while d != REPO and os.path.isdir(d) and not [f for f in os.listdir(d) if f != ".DS_Store"]:
                for f in os.listdir(d):
                    os.remove(os.path.join(d, f))
                os.rmdir(d)
                d = os.path.dirname(d)
    return moved


if __name__ == "__main__":
    if sys.argv[1:2] == ["--disk"]:              # re-run the disk moves of an already written change set
        print(move_on_disk(json.load(open(sys.argv[2]))["ops"]), "files moved on disk")
        sys.exit()
    main()
