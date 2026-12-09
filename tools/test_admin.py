#!/usr/bin/env python3
"""
Offline tests for the admin page's parts: new-course proposals (sorter/newcourse.py and decide.py), the plan edits the
page sends (admin.save_decisions / ready_to_apply), sort_inbox.py apply registering an approved course, and the keyless
Drive folder parser.
    python3 tools/test_admin.py
"""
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


def make_repo():
    root = tempfile.mkdtemp(prefix="sej-admin-")
    shutil.copytree(HERE, os.path.join(root, "tools"), ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(os.path.join(os.path.dirname(HERE), "CONVENTIONS.md"), root)
    os.makedirs(os.path.join(root, "catalog", "changes"))
    bca = "Faculty-of-Science/BCA/Sem1/CCB152_Fundamentals-of-Information-Technology"
    with open(os.path.join(root, "catalog", "base.jsonl"), "w") as fh:
        fh.write(json.dumps({"p": f"{bca}/Unit-1/Class-Notes_Unit-1_2024-25.pdf", "s": 10, "h": "0" * 64, "t": 1}) + "\n")
    pg = {"umbrella": "Faculty-of-Engineering-and-Technology/BTech-and-BE", "labels": {"BCA": "BCA · B.Sc. (Hons.) Computer Applications"},
          "programmes": [{"id": "bsc-ca", "degree": "BCA ·", "name": "B.Sc. (Hons.) Computer Applications", "short": "BCA",
                          "branch": "Faculty-of-Science/BCA", "semesters": {"1": [{"p": bca, "c": "CCB152"}]}, "official": [], "published": True}],
          "courses": {bca: {"title": "Fundamentals of Information Technology", "codes": ["CCB152"], "be": [], "old": [],
                            "progs": {"bsc-ca": [1]}, "kind": "core"}},
          "umbrellas": {"Faculty-of-Science": "Faculty of Science"}}
    with open(os.path.join(root, "catalog", "programmes.json"), "w") as fh:
        fh.write(json.dumps(pg, indent=1) + "\n")
    with open(os.path.join(root, "catalog", "sources.json"), "w") as fh:
        json.dump({"sources": []}, fh)
    return root


def pdf_bytes(text):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (400, 560), "white")
    ImageDraw.Draw(im).text((30, 30), text, fill="black")
    buf = io.BytesIO()
    im.save(buf, "PDF")
    return buf.getvalue()


def main():
    root = make_repo()
    sys.path.insert(0, os.path.join(root, "tools"))
    os.chdir(root)
    import rules
    import sej
    from sorter import courses, decide, newcourse
    sej_state = sej.load_state()
    ar = courses.Archive(root, sej_state, sej, rules, local_root=root)

    print("rules")
    ok(rules.umbrella_depth("Faculty-of-Commerce/BCom/Sem1/X".split("/")) == 1, "a new faculty folder is an umbrella")
    ok(rules.umbrella_depth("Faculty-of-Engineering-and-Technology/BTech-and-BE/X".split("/")) == 2, "B.Tech keeps its two-level umbrella")
    ok(rules.umbrella_depth("Random-Folder/BCom".split("/")) == 0, "other top folders are not umbrellas")

    print("new courses in decisions")
    items = [{"id": f"f000{i}", "src": f"Semester 1/u{i}.pdf", "ext": "pdf", "name": f"u{i}.pdf", "path": None} for i in range(1, 6)]
    ctx = decide.Context(ar, rules, items)
    stat = "Faculty-of-Science/BSc/Sem1/STBSMJ1001_Descriptive-Statistics"
    out, err = ctx.check({"id": "f0001", "action": "place", "reason": "x", "folder": stat + "/Unit-1", "name": "Class-Notes_Unit-1_2026-27.pdf"})
    ok(out is None and "new_course" in err, "an unknown course without a proposal is refused, with a hint")
    out, err = ctx.check({"id": "f0001", "action": "place", "reason": "x", "folder": stat + "/Unit-1", "name": "Class-Notes_Unit-1_2026-27.pdf",
                          "new_course": {"title": "Descriptive Statistics", "programme": "bsc-ca"}})
    ok(out is None and "is programme" not in (err or "") and "BCA" in err, "a course can't claim a programme that lives elsewhere")
    out, err = ctx.check({"id": "f0001", "action": "place", "reason": "x", "folder": stat + "/Unit-1", "name": "Class-Notes_Unit-1_2026-27.pdf",
                          "new_course": {"title": "Descriptive Statistics"}})
    ok(out is None and "new_programme" in err, "a new programme folder needs new_programme")
    out, err = ctx.check({"id": "f0001", "action": "place", "reason": "x", "folder": stat + "/Unit-1", "name": "Class-Notes_Unit-1_2026-27.pdf",
                          "confidence": 0.9, "new_course": {"title": "Descriptive Statistics", "evidence": "syllabus header",
                                                            "new_programme": {"id": "bsc", "name": "Bachelor of Science (Hons.)", "short": "B.Sc."}}})
    ok(err is None and out["new_course"]["programme"] == "bsc" and "new course" in out["flags"], "a proposed course + programme is accepted")
    items[0]["outcome"] = out
    out2, err = ctx.check({"id": "f0002", "action": "place", "reason": "x", "folder": stat + "/Syllabus", "name": "STBSMJ1001_Syllabus_2025-26.pdf"})
    ok(err is None and out2["new_course"]["path"] == stat, "later files of the same new course need no proposal")
    items[1]["outcome"] = out2
    maths = "Faculty-of-Science/BSc/Sem1/MMBSMN1004_Calculus-of-Single-Variable"
    out3, err = ctx.check({"id": "f0003", "action": "place", "reason": "x", "folder": maths + "/Unit-1", "name": "Class-Notes_Unit-1_2026-27.pdf",
                           "new_course": {"title": "Calculus of Single Variable"}})
    ok(err is None and out3["new_course"]["new_programme"]["id"] == "bsc", "a second course joins the programme proposed earlier in the upload")
    items[2]["outcome"] = out3
    out4, err = ctx.check({"id": "f0004", "action": "place", "reason": "x", "folder": "Faculty-of-Science/BSc/Sem1/Calculus/Unit-1",
                           "name": "Class-Notes_Unit-1.pdf", "new_course": {"title": "Calculus"}})
    ok(out4 is None and "CODE_Title" in err, "a new course folder must start with its course code")
    com = "Faculty-of-Commerce/BCom/Sem1/CMB1101_Financial-Accounting"
    out5, err = ctx.check({"id": "f0005", "action": "place", "reason": "x", "folder": com + "/PYQs-and-Assignments", "name": "Sem-End_2025-26.pdf",
                           "new_course": {"title": "Financial Accounting", "new_programme": {"id": "bcom", "name": "Bachelor of Commerce (Hons.)", "short": "B.Com."}}})
    ok(err is None and out5["new_course"]["new_programme"].get("faculty") == "Faculty of Commerce", "a new faculty gets a display name")
    items[4]["outcome"] = out5

    items.append({"id": "f0006", "src": "x/syl.pdf", "ext": "pdf", "name": "syl.pdf", "path": None})
    ctx.items["f0006"] = items[-1]
    out6, err = ctx.check({"id": "f0006", "action": "place", "reason": "x", "folder": "Faculty-of-Engineering-and-Technology/Diploma-Engineering/_Curriculum",
                           "name": "Applied-Physics_Syllabus.pdf"})
    ok(out6 is None, "no _Curriculum in a programme folder that doesn't exist")
    out6, err = ctx.check({"id": "f0006", "action": "place", "reason": "x", "folder": "Faculty-of-Science/BCA/_Curriculum", "name": "Course-Structure.pdf"})
    ok(err is None, "_Curriculum of an existing programme is fine")
    out6, err = ctx.check({"id": "f0006", "action": "place", "reason": "x", "folder": "Faculty-of-Science/BSc/_Curriculum", "name": "Course-Structure.pdf"})
    ok(err is None, "…and of a programme proposed in this upload")
    items.pop()
    out7, err = ctx.check({"id": "f0004", "action": "place", "reason": "x", "folder": "Faculty-of-Science/BSc-Hons/Sem1/STBSMJ1002_Categorical-Data/Unit-1",
                           "name": "Class-Notes_Unit-1.pdf", "new_course": {"title": "Categorical Data", "new_programme": {"id": "bsc", "name": "Bachelor of Science (Hons.)", "short": "B.Sc."}}})
    ok(out7 is None and "already proposed" in err, "parallel batches can't give one programme two folders")

    print("registering approved courses")
    changed = newcourse.register(newcourse.proposals(items), root)
    pg = json.load(open(os.path.join(root, "catalog", "programmes.json")))
    bsc = next(p for p in pg["programmes"] if p["id"] == "bsc")
    ok(any("new programme B.Sc." in c for c in changed) and bsc["branch"] == "Faculty-of-Science/BSc", "the programme is created")
    ok({x["p"] for x in bsc["semesters"]["1"]} == {stat, maths}, "its semester 1 lists both courses")
    ok(pg["courses"][stat]["progs"] == {"bsc": [1]} and pg["labels"]["BSc"] == "B.Sc. · Bachelor of Science (Hons.)", "course entry and label")
    ok(pg["umbrellas"]["Faculty-of-Commerce"] == "Faculty of Commerce", "the new faculty is named")
    ok(newcourse.register(newcourse.proposals(items), root) == [], "registering again changes nothing")

    print("plan edits from the page")
    shutil.copy(os.path.join(root, "catalog", "programmes.json"), os.path.join(root, "catalog", "programmes.registered.json"))
    with open(os.path.join(root, "catalog", "programmes.json"), "w") as fh:     # back to before registration
        json.dump({**json.load(open(os.path.join(root, "catalog", "programmes.registered.json"))),
                   "programmes": [p for p in pg["programmes"] if p["id"] == "bsc-ca"],
                   "courses": {k: v for k, v in pg["courses"].items() if "BCA" in k}}, fh, indent=1)
    import admin
    from sorter import stages
    sid = "abcdefgh1234"
    work = os.path.join(root, ".sej-cache", "sort", f"contrib-{sid}")
    inbox = os.path.join(root, "_Inbox", f"Contrib-{sid}")
    os.makedirs(work)
    os.makedirs(inbox)
    for it in items:
        p = os.path.join(inbox, os.path.basename(it["src"]))
        open(p, "wb").write(pdf_bytes(it["src"]))
        it.update(path=p, orig_path=p, size=os.path.getsize(p), info={"pages": 1})
    items[3]["outcome"] = {"action": "review", "reason": "unclear", "suggested": f"{stat}/Unit-2/Class-Notes_Unit-2_2026-27.pdf"}
    plan = {"slug": f"contrib-{sid}", "inputs": [inbox], "credit": "Abdul Mustafa", "note": "", "permission": None, "submission": sid,
            "notes": [], "usage": {}, "items": items, "staged": True}
    stages.save_json(os.path.join(work, "plan.json"), plan, root)
    errs = admin.save_decisions(sid, {"items": {"f0001": {"action": "place", "path": "Faculty-of-Science/BSc/Sem1/Nope/Unit-1/x.pdf"}}})
    ok("f0001" in errs, "a bad path comes back as an error for that file")
    errs = admin.save_decisions(sid, {"items": {"f0001": {"action": "place", "path": stat + "/Unit-1/Class-Notes_Unit-1_2026-27.pdf", "year": "2026-27"}}})
    ok("f0001" in errs and "approve" in errs["f0001"], "a file in an unapproved new course can't be placed")
    errs = admin.save_decisions(sid, {"items": {"f0001": {"action": "place", "path": stat + "/Unit-1/Class-Notes_Unit-1_2026-27.pdf", "year": "2026-27"},
                                                "f0004": {"action": "place", "path": stat + "/Unit-2/Class-Notes_Unit-2_2026-27.pdf"},
                                                "f0003": {"action": "hold"}},
                                      "new_courses": {stat: {"approved": True, "title": "Descriptive Statistics"},
                                                      maths: {"approved": True}, com: {"approved": False}}})
    ok(errs == {}, "approving the course lets its files through; a review file can be placed by hand")
    p2 = admin.load_plan(sid)
    by = {it["id"]: it["outcome"] for it in p2["items"]}
    ok(by["f0003"]["action"] == "review" and by["f0003"]["held"], "an unticked file is held, not published")
    ok(by["f0004"]["action"] == "place" and by["f0004"]["new_course"]["path"] == stat, "the hand-placed file joins the new course")
    ok(all(r.get("approved") for r in admin.course_recs(p2["items"], stat)), "approval reaches every file of the course")
    ok(admin.ready_to_apply(sid) == [], "ready to apply")
    by = {it["id"]: it["outcome"] for it in admin.load_plan(sid)["items"]}
    ok(by["f0005"]["action"] == "review" and "wasn't approved" in by["f0005"]["reason"], "files of an unapproved new course wait")

    print("apply")
    r = subprocess.run([sys.executable, "tools/sort_inbox.py", "apply", f"contrib-{sid}"], cwd=root, capture_output=True, text=True)
    ok(r.returncode == 0 and "Applied" in r.stdout, "sort_inbox.py apply runs: " + (r.stdout + r.stderr)[-300:].replace("\n", " | "))
    pg = json.load(open(os.path.join(root, "catalog", "programmes.json")))
    ok(stat in pg["courses"] and "Faculty-of-Commerce/BCom/Sem1/CMB1101_Financial-Accounting" not in pg["courses"],
       "only the approved course was registered")
    ch = sorted(os.listdir(os.path.join(root, "catalog", "changes")))[-1]
    c = json.load(open(os.path.join(root, "catalog", "changes", ch)))
    ok(c["source"]["kind"] == "contribution" and c["source"]["submission"] == sid and stat in c["source"]["new_courses"],
       "the change set records the contribution and the new course")
    ok({o["p"] for o in c["ops"]} == {f"{stat}/Unit-1/Class-Notes_Unit-1_2026-27.pdf", f"{stat}/Syllabus/STBSMJ1001_Syllabus_2025-26.pdf",
                                      f"{stat}/Unit-2/Class-Notes_Unit-2_2026-27.pdf"}, "exactly the approved files were added")
    ok(os.path.exists(os.path.join(root, f"{stat}/Unit-1/Class-Notes_Unit-1_2026-27.pdf")), "and copied into the archive")
    r = subprocess.run([sys.executable, "tools/sej.py", "check"], cwd=root, capture_output=True, text=True)
    ok("0 problems" in r.stdout, "the catalog checks clean: " + r.stdout.strip()[-120:])

    print("drive")
    import drive_fetch
    html = ('<div class="flip-entries"><div class="flip-entry" id="entry-1AbcdefghijK" tabindex="0"><div class="flip-entry-info">'
            '<a href="https://drive.google.com/drive/folders/1AbcdefghijK" target="_blank"><div class="flip-entry-title">Sem &amp; 1</div></a></div></div>'
            '<div class="flip-entry" id="entry-1Zyxwvutsrqp"><div class="flip-entry-info"><a href="https://drive.google.com/file/d/1Zyxwvutsrqp/view?usp=drive_web">'
            '<div class="flip-entry-title">Unit 1.pdf</div></a></div></div>'
            '<div class="flip-entry" id="entry-1DocDocDocDoc"><div class="flip-entry-info"><a href="https://docs.google.com/document/d/1DocDocDocDoc/edit">'
            '<div class="flip-entry-title">Notes</div></a></div></div></div>')
    e = drive_fetch.parse_embed(html)
    ok([x[1] for x in e] == ["Sem & 1", "Unit 1.pdf", "Notes"], "embedded folder entries are read")
    ok([drive_fetch.kind_of(x[2]) for x in e] == ["folder", "file", "document"], "folders, files and Google Docs are told apart")
    ok(admin.nice_name("ABDUL MUSTAFA") == "Abdul Mustafa" and admin.nice_name("Md. Adnan") == "Md. Adnan", "contributor names are tidied")

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{PASS} checks passed")


if __name__ == "__main__":
    main()
