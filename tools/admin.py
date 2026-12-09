#!/usr/bin/env python3
"""
The admin page: contributions in, files sorted by the AI, you approve, everything else happens by itself.

    .venv/bin/python tools/admin.py            opens http://127.0.0.1:8765 in your browser (this Mac only)
    .venv/bin/python tools/admin.py --no-open  same, without opening the browser

What it does, per contribution from the site's Contribute page:
  1. fetch    uploaded files (tools/intake.py pull) and Drive links (tools/drive_fetch.py) → _Inbox/Contrib-<id>/
  2. sort     tools/sort_inbox.py prepare + decide: the AI proposes a place (or a new course) for every file
  3. you      look at each file, its proposed path and reason; change a path, hold or reject a file; approve
  4. publish  sort_inbox.py apply, intake.py done (the contributor sees 'published'), upload to Hugging Face,
              build both sites, deploy them with wrangler, commit the catalog (and push, if ticked), purge the inbox
New contributions are fetched and sorted automatically every few minutes while the page runs, so they are ready
when you look. Nothing is published without your click. Needs catalog/intake-config.json, catalog/llm-config.json
and catalog/hf-config.json (as for the command-line tools) and, for deploying, a logged-in `npx wrangler`.
"""
import argparse
import html
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import intake  # noqa: E402
import rules  # noqa: E402
import sej  # noqa: E402
from sorter import courses, newcourse, stages, util  # noqa: E402

PY = sys.executable
STATE_DIR = os.path.join(REPO, ".sej-cache", "admin")
SORT_DIR = os.path.join(REPO, ".sej-cache", "sort")
SETTINGS = os.path.join(STATE_DIR, "settings.json")
PROJECT = "sadaqah-e-jariyah"
POLL_S = 300
OPEN_STATUSES = ("received", "sorting", "in_review", "needs_info")
CATALOG_FILES = ["catalog/programmes.json", "catalog/sources.json", "catalog/people.json", "catalog/extra-courses.json"]
DEFAULTS = {"auto_sort": True, "deploy": True, "push": True}


# ── small helpers ─────────────────────────────────────────────────────────
def now():
    return int(time.time())


def sdir(sid):
    if not re.fullmatch(r"[a-z0-9]{6,20}", sid or ""):
        raise ValueError("bad id")
    d = os.path.join(STATE_DIR, sid)
    os.makedirs(d, exist_ok=True)
    return d


def slug(sid):
    return f"contrib-{sid}"


def load(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


LOCK = threading.RLock()


def state(sid):
    return load(os.path.join(sdir(sid), "state.json"), {"id": sid, "stage": "new"})


def set_state(sid, **kw):
    with LOCK:
        s = state(sid)
        s.update(kw, updated=now())
        save(os.path.join(sdir(sid), "state.json"), s)
        return s


def settings():
    return {**DEFAULTS, **load(SETTINGS, {})}


def nice_name(name):
    """'ABDUL MUSTAFA' → 'Abdul Mustafa'; names typed in mixed case are kept as they are."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if name and (name.isupper() or name.islower()) and not re.search(r"\d", name):
        return " ".join(w if w.lower() in ("ul", "ur", "al", "ud", "bin", "e") else w.capitalize() for w in name.lower().split())
    return name


class Log:
    """Appends to a contribution's log (or the publish log) and to the console."""

    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def __call__(self, line):
        line = str(line).rstrip()
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%H:%M:%S ") + line + "\n")
        print(line, flush=True)


def run(cmd, log, env=None, ok_codes=(0,)):
    """Run a command in the repo, streaming its output to the log. Returns (code, full output)."""
    log("$ " + " ".join(cmd if not isinstance(cmd, str) else [cmd]))
    p = subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         env={**os.environ, "PYTHONUNBUFFERED": "1", **(env or {})})
    out = []
    last = ""
    for line in p.stdout:
        line = line.rstrip("\n")
        if "\r" in line:                       # progress bars: keep the last frame only
            line = line.split("\r")[-1]
        if "%|" in line and line[:40] == last[:40]:
            continue
        last = line
        out.append(line)
        log("  " + line)
    p.wait()
    if p.returncode not in ok_codes:
        raise RuntimeError(f"{os.path.basename(cmd[1] if len(cmd) > 1 else cmd[0])} failed (exit {p.returncode})")
    return p.returncode, "\n".join(out)


# ── the pipeline ──────────────────────────────────────────────────────────
def job_prepare(sid):
    """Fetch the contribution's files and let the AI sort them. Safe to run again (it resumes)."""
    d = sdir(sid)
    log = Log(os.path.join(d, "log.txt"))
    set_state(sid, stage="fetching", error=None)
    sub = intake.call(f"/api/admin/submissions/{sid}")
    credit = nice_name(sub.get("credit")) or "anonymous contributor"
    set_state(sid, credit=credit)
    inbox = os.path.join(REPO, "_Inbox", f"Contrib-{sid}")
    work = os.path.join(SORT_DIR, slug(sid))
    if os.path.exists(os.path.join(work, "applied.json")):
        set_state(sid, stage="applied")
        return
    if not os.path.exists(os.path.join(work, "plan.json")):
        log(f"Fetching {sid} from {credit}")
        run([PY, "tools/intake.py", "pull", sid], log)       # uploaded files, and marks it 'sorting' for the contributor
        import drive_fetch
        others = []
        for i, link in enumerate(sub.get("links") or [], 1):
            if not drive_fetch.drive_id(link) or "google.com" not in link:
                others.append(link)
                continue
            dest = inbox if len(sub["links"]) == 1 else os.path.join(inbox, f"link-{i}")
            files, problems = drive_fetch.fetch(link, dest, log)
            log(f"  {link}: {len(files)} files" + ("" if not problems else f", {len(problems)} problems"))
            for pr in problems:
                log("    problem: " + pr)
            if problems:
                set_state(sid, fetch_problems=(state(sid).get("fetch_problems") or []) + problems[:50])
        if others:
            set_state(sid, other_links=others)
        n = sum(len(fs) for _, _, fs in os.walk(inbox)) if os.path.isdir(inbox) else 0
        if not n:
            set_state(sid, stage="error", error="No files could be fetched. Check the links (they must be shared with "
                      "'Anyone with the link') or ask the contributor.")
            return
        note = [f"Contribution {sid} from the site's Contribute page."]
        if sub.get("course_hint"):
            note.append(f"Course they picked: {sub['course_hint']}")
        if sub.get("context"):
            note.append(f"Their description: {sub['context']}")
        set_state(sid, stage="sorting")
        rel = os.path.relpath(inbox, REPO)
        for _ in range(20):                                   # prepare is budgeted; run until it says PREPARED
            _, out = run([PY, "tools/sort_inbox.py", "prepare", rel, "--name", slug(sid), "--credit", credit,
                          "--note", " ".join(note)[:1500], "--submission", sid, "--budget", "600"], log)
            if "PREPARED" in out:
                break
        else:
            raise RuntimeError("preparing the files didn't finish")
        for _ in range(3):                                    # decide resumes after a failed batch
            code, out = run([PY, "tools/sort_inbox.py", "decide", slug(sid)], log, ok_codes=(0, 1))
            if code == 0:
                break
        else:
            raise RuntimeError("the AI couldn't decide every file; press Sort again to continue")
    set_state(sid, stage="ready")
    try:
        intake.call(f"/api/admin/submissions/{sid}", "POST", {"status": "in_review"})
    except Exception:  # noqa: BLE001 — the contributor's status is a nicety
        pass
    log("Ready for review")


def job_approve(sid):
    """Carry out the plan you approved, tell the contributor, and queue a publish."""
    d = sdir(sid)
    log = Log(os.path.join(d, "log.txt"))
    work = os.path.join(SORT_DIR, slug(sid))
    set_state(sid, stage="approving", error=None)
    if not os.path.exists(os.path.join(work, "applied.json")):
        for _ in range(10):
            _, out = run([PY, "tools/sort_inbox.py", "apply", slug(sid)], log)
            if os.path.exists(os.path.join(work, "applied.json")):
                break
    applied = load(os.path.join(work, "applied.json"), None)
    if not applied:
        raise RuntimeError("apply didn't finish")
    change = os.path.join("catalog", "changes", applied["change"])
    s = set_state(sid, stage="applied", change=change)
    plan = stages.load_json(os.path.join(work, "plan.json"), REPO)
    placed = sum(1 for it in plan["items"] if (it.get("outcome") or {}).get("action") == "place")
    if not s.get("told"):
        note = s.get("contributor_note") or (f"{placed} file{'s' if placed != 1 else ''} added to the archive. Thank you!")
        run([PY, "tools/intake.py", "done", sid, change, "--note", note], log)
        set_state(sid, told=True)
    log(f"Applied: {change}")
    enqueue("publish", None)


def job_publish(_):
    """Everything applied but not yet live: upload, build, deploy, commit, push, purge."""
    log = Log(os.path.join(STATE_DIR, "publish.log"))
    subs = [s for s in all_states() if s.get("stage") in ("applied", "publishing")]
    if not subs:
        return
    for s in subs:
        set_state(s["id"], stage="publishing", error=None)
    cfg = settings()
    try:
        log(f"Publishing {', '.join(s['id'] for s in subs)}")
        run([PY, "tools/hf_publish.py", "scan"], log)
        for _ in range(30):
            _, out = run([PY, "tools/hf_publish.py", "push", "--batch-mb", "80", "--no-delete", "--budget", "900"], log)
            if "in sync" in out:
                break
        else:
            raise RuntimeError("the upload to Hugging Face didn't finish")
        for env in ("staging", "production"):
            run([PY, "tools/hf_publish.py", "site", "--env", env], log)
        for p in ("_dist/brand/intro.webp", "_dist-staging/brand/intro.webp"):
            if os.path.exists(os.path.join(REPO, p)):
                os.remove(os.path.join(REPO, p))
        if cfg["deploy"]:
            npx = shutil.which("npx")
            if not npx:
                raise RuntimeError("npx not found: install Node.js, or untick 'Deploy' and run wrangler yourself")
            run([npx, "wrangler", "pages", "deploy", "_dist-staging", "--project-name", PROJECT, "--branch", "staging"], log)
            run([npx, "wrangler", "pages", "deploy", "_dist", "--project-name", PROJECT, "--branch", "production"], log)
        changes = [s["change"] for s in subs if s.get("change")]
        paths = [p for p in CATALOG_FILES + changes if os.path.exists(os.path.join(REPO, p))]
        run(["git", "add", "--"] + paths, log)
        code, _ = run(["git", "diff", "--cached", "--quiet", "--"] + paths, log, ok_codes=(0, 1))
        if code == 1:
            who = ", ".join(sorted({s.get("credit") or "?" for s in subs}))
            msg = (f"Publish contributions from {who}\n\n" + "\n".join(f"- {s['id']}: {s.get('change', '')}" for s in subs) +
                   "\n\nSorted with tools/admin.py and approved by the maintainer.")
            run(["git", "commit", "-q", "-m", msg, "--"] + paths, log)
            if cfg["push"]:
                run(["git", "push"], log, env={"GIT_TERMINAL_PROMPT": "0"})
        for s in subs:
            try:
                run([PY, "tools/intake.py", "purge", s["id"]], log)
            except RuntimeError as e:
                log(f"  purge failed (harmless): {e}")
            inbox = os.path.join(REPO, "_Inbox", f"Contrib-{s['id']}")
            if os.path.isdir(inbox):
                shutil.rmtree(inbox, ignore_errors=True)
            set_state(s["id"], stage="published", published=now())
        log("Published" + ("" if cfg["deploy"] else " (built; deploy with wrangler yourself)"))
    except Exception as e:
        for s in subs:
            set_state(s["id"], stage="applied", error=f"publishing stopped: {e}. Press Retry publish.")
        raise


def job_reject(sid, note):
    log = Log(os.path.join(sdir(sid), "log.txt"))
    intake.call(f"/api/admin/submissions/{sid}", "POST", {"status": "rejected", "note": note or "Not added to the archive."})
    try:
        intake.call(f"/api/admin/submissions/{sid}/purge", "POST", {})
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(os.path.join(REPO, "_Inbox", f"Contrib-{sid}"), ignore_errors=True)
    set_state(sid, stage="rejected", error=None)
    log("Rejected: " + (note or ""))


def job_ask(sid, note):
    intake.call(f"/api/admin/submissions/{sid}", "POST", {"status": "needs_info", "note": note})
    set_state(sid, stage="needs_info", error=None)
    Log(os.path.join(sdir(sid), "log.txt"))("Asked the contributor: " + note)


# ── one worker, one job at a time (the steps share the repo, the catalog and the network) ──
JOBS = queue.Queue()
PENDING = set()
CURRENT = {"job": None, "since": None}


def enqueue(kind, sid, *args):
    key = (kind, sid)
    with LOCK:
        if key in PENDING:
            return False
        PENDING.add(key)
        if sid:
            set_state(sid, queued=kind)
    JOBS.put((kind, sid, args))
    return True


def worker():
    fns = {"prepare": job_prepare, "approve": job_approve, "publish": job_publish, "reject": job_reject, "ask": job_ask}
    while True:
        kind, sid, args = JOBS.get()
        with LOCK:
            PENDING.discard((kind, sid))
            CURRENT.update(job=f"{kind} {sid or ''}".strip(), since=now())
        try:
            if sid:
                set_state(sid, queued=None)
            fns[kind](sid, *args)
        except Exception as e:  # noqa: BLE001
            msg = str(e) or type(e).__name__
            path = os.path.join(sdir(sid), "log.txt") if sid else os.path.join(STATE_DIR, "publish.log")
            Log(path)("ERROR: " + msg + "\n" + traceback.format_exc(limit=3))
            if sid and kind == "prepare":
                set_state(sid, stage="error", error=msg)
            elif sid and kind == "approve":
                applied = os.path.exists(os.path.join(SORT_DIR, slug(sid), "applied.json"))
                set_state(sid, stage="applied" if applied else "ready", error=msg)
            elif sid:
                set_state(sid, error=msg)
        finally:
            with LOCK:
                CURRENT.update(job=None, since=None)


def poller():
    """New contributions are fetched and sorted in the background so they are ready when you look."""
    while True:
        try:
            if settings()["auto_sort"]:
                for s in intake.call("/api/admin/submissions?status=received")["submissions"]:
                    st = state(s["id"])
                    if st.get("stage") in ("new", None) and not st.get("queued"):
                        enqueue("prepare", s["id"])
        except Exception as e:  # noqa: BLE001 — offline, or the intake isn't set up
            print("poll:", e, flush=True)
        time.sleep(POLL_S)


def all_states():
    out = []
    if os.path.isdir(STATE_DIR):
        for sid in os.listdir(STATE_DIR):
            p = os.path.join(STATE_DIR, sid, "state.json")
            if os.path.exists(p):
                out.append(load(p, {}))
    return out


# ── reading and editing a plan ────────────────────────────────────────────
def plan_path(sid):
    return os.path.join(SORT_DIR, slug(sid), "plan.json")


def load_plan(sid):
    p = plan_path(sid)
    return stages.load_json(p, REPO) if os.path.exists(p) else None


def archive():
    return courses.Archive(REPO, sej.load_state(), sej, rules, local_root=REPO)


def view_item(it):
    o = it.get("outcome") or {}
    i = it.get("info") or {}
    path = it.get("path") or ""
    return {"id": it["id"], "src": it["src"], "ext": it.get("ext"), "size": it.get("size") or 0, "pages": i.get("pages"),
            "parent": it.get("parent"), "viewable": bool(path) and os.path.exists(path) and util.ext_of(path) in ("pdf", "jpg", "jpeg", "png"),
            "action": o.get("action"), "path": o.get("path"), "reason": o.get("reason"), "confidence": o.get("confidence"),
            "flags": o.get("flags") or [], "meta": o.get("meta") or {}, "target": o.get("target") or o.get("of"),
            "category": o.get("category"), "suggested": o.get("suggested"), "held": bool(o.get("held")),
            "new_course": (o.get("new_course") or {}).get("path"), "convert_to": o.get("convert_to")}


def save_decisions(sid, body):
    """Apply your edits to the plan. Every placement is checked against the archive rules; nothing is saved on error."""
    plan = load_plan(sid)
    if not plan:
        raise ValueError("not sorted yet")
    if os.path.exists(os.path.join(SORT_DIR, slug(sid), "applied.json")):
        raise ValueError("already applied")
    items = {it["id"]: it for it in plan["items"]}
    ar = archive()
    props = newcourse.proposals(plan["items"])
    for path, ed in (body.get("new_courses") or {}).items():       # edits to proposed courses / programmes
        for rec in course_recs(plan["items"], path):              # every file of that course carries a copy
            if ed.get("title"):
                rec["title"] = util.clean_text(ed["title"], 100)
            if rec.get("new_programme"):
                for k in ("name", "short"):
                    if ed.get(k):
                        rec["new_programme"][k] = util.clean_text(ed[k], 80)
            rec["approved"] = bool(ed.get("approved"))
        pid = (props.get(path) or {}).get("new_programme", {}).get("id")
        if pid:                                                    # one programme, one name, across its courses
            src = props[path]["new_programme"]
            for it in plan["items"]:
                for rec in course_recs([it], None):
                    if rec.get("new_programme", {}).get("id") == pid:
                        rec["new_programme"].update(name=src["name"], short=src["short"])
    approved_new = {p for p, r in props.items() if r.get("approved") and p not in ar.known}
    errors, taken = {}, set(ar.state)
    for iid, ed in (body.get("items") or {}).items():
        it = items.get(iid)
        if not it:
            continue
        o = dict(it.get("outcome") or {})
        act = ed.get("action")
        if act == "place":
            path = str(ed.get("path") or o.get("path") or o.get("suggested") or "").strip().strip("/")
            folder, _, name = path.rpartition("/")
            ext = o.get("convert_to") or (it["ext"] if it["ext"] not in ("md", "txt") else "pdf")
            course = rules.course_prefix(folder)
            new = set(props) if course in props else set()
            err = (rules.check_destination(folder, name, ext, ar.known, new) or rules.check_format(folder, name))
            if not err and path in taken:
                err = "a file with this path is already in the archive"
            if not err and course in props and course not in ar.known and course not in approved_new:
                err = "its course is a new course you haven't approved (tick it above, or hold this file)"
            if err:
                errors[iid] = err
                continue
            o.update(action="place", path=path, held=False, by_admin=True)
            if course in props and course not in ar.known:
                o["new_course"] = props[course]
            else:
                o.pop("new_course", None)
            meta = dict(o.get("meta") or {})
            if "year" in ed:
                y = str(ed.get("year") or "").strip()
                if y and not re.fullmatch(r"(19|20)\d\d-\d\d", y):
                    errors[iid] = "year must look like 2024-25"
                    continue
                meta["year"] = y
                meta = {k: v for k, v in meta.items() if v}
            o["meta"] = meta
        elif act == "hold":
            if o.get("action") == "place":
                o = {"action": "review", "reason": "held by the maintainer", "suggested": o.get("path"), "held": True,
                     "was": {k: o.get(k) for k in ("path", "meta", "new_course", "convert_to", "confidence", "reason")}}
        elif act == "unhold" and o.get("held") and o.get("was", {}).get("path"):
            w = o["was"]
            o = {"action": "place", **{k: v for k, v in w.items() if v is not None}, "by_admin": True}
        elif act == "reject":
            cat = ed.get("category") if ed.get("category") in ("copyright", "personal_data", "not_study_material",
                                                                "out_of_scope", "unreadable", "still_due") else "not_study_material"
            o = {"action": "reject", "category": cat, "reason": util.clean_text(ed.get("reason"), 300) or o.get("reason") or cat,
                 "by_admin": True}
        else:
            continue
        it["outcome"] = o
        if o.get("action") == "place":
            taken.add(o["path"])
    if errors:
        return errors
    stages.save_json(plan_path(sid), plan, REPO)
    return {}


def course_recs(items, path):
    """The new-course records (on placements, and on held files) for one course path, or all of them (path=None)."""
    out = []
    for it in items:
        o = it.get("outcome") or {}
        for rec in (o.get("new_course"), (o.get("was") or {}).get("new_course")):
            if isinstance(rec, dict) and (path is None or rec.get("path") == path):
                out.append(rec)
    return out


def ready_to_apply(sid):
    """Before approving: unapproved new courses hold their files. Returns a list of problems (empty = fine)."""
    plan = load_plan(sid)
    ar = archive()
    changed, problems = False, []
    for it in plan["items"]:
        o = it.get("outcome") or {}
        nc = o.get("new_course")
        if o.get("action") == "place" and nc and nc["path"] not in ar.known and not nc.get("approved"):
            it["outcome"] = {"action": "review", "reason": "its new course wasn't approved", "suggested": o["path"],
                             "held": True, "was": {k: o.get(k) for k in ("path", "meta", "new_course", "convert_to", "confidence", "reason")}}
            changed = True
    if changed:
        stages.save_json(plan_path(sid), plan, REPO)
    if not any((it.get("outcome") or {}).get("action") in ("place", "duplicate", "credit", "link") for it in plan["items"]):
        problems.append("nothing would be added: approve at least one file, or reject the contribution")
    return problems


# ── HTTP ──────────────────────────────────────────────────────────────────
TOKEN = secrets.token_urlsafe(24)
PAGE = os.path.join(HERE, "admin.html")


def overview():
    try:
        subs = intake.call("/api/admin/submissions")["submissions"]
        online = True
    except Exception:  # noqa: BLE001
        subs, online = [], False
    local = {s["id"]: s for s in all_states()}
    rows = []
    for s in subs:
        st = local.pop(s["id"], {})
        rows.append({"id": s["id"], "status": s["status"], "created": s["created"] // 1000, "bytes": s.get("total_bytes") or 0,
                     "credit": nice_name(s.get("credit")) or "anonymous", "hint": s.get("course_hint") or "",
                     "stage": st.get("stage") or ("published" if s["status"] == "published" else
                                                  "rejected" if s["status"] in ("rejected", "abandoned") else "new"),
                     "queued": st.get("queued"), "error": st.get("error")})
    for st in local.values():                                     # known here, gone from the intake list
        rows.append({"id": st["id"], "status": "?", "created": st.get("updated", 0), "bytes": 0, "credit": st.get("credit", ""),
                     "hint": "", "stage": st.get("stage"), "queued": st.get("queued"), "error": st.get("error")})
    with LOCK:
        cur = dict(CURRENT)
        waiting = sorted(f"{k} {s or ''}".strip() for k, s in PENDING)
    return {"subs": rows, "online": online, "job": cur, "waiting": waiting, "settings": settings()}


def detail(sid):
    sub = {}
    try:
        sub = intake.call(f"/api/admin/submissions/{sid}")
    except Exception:  # noqa: BLE001
        pass
    st = state(sid)
    plan = load_plan(sid)
    out = {"id": sid, "state": st, "sub": {k: sub.get(k) for k in ("credit", "course_hint", "context", "links", "status", "created", "note")},
           "files": [{"name": f.get("name"), "size": f.get("size")} for f in sub.get("files") or []]}
    out["sub"]["credit"] = nice_name(out["sub"].get("credit"))
    if plan:
        ar = archive()
        out["items"] = [view_item(it) for it in plan["items"]]
        props = newcourse.proposals(plan["items"])
        for it in plan["items"]:                                  # held files remember their proposal
            w = ((it.get("outcome") or {}).get("was") or {}).get("new_course")
            if w:
                props.setdefault(w["path"], w)
        out["new_courses"] = [{**r, "exists": r["path"] in ar.known} for r in props.values()]
        out["notes"] = plan.get("notes") or []
        out["usage"] = plan.get("usage")
        out["applied"] = os.path.exists(os.path.join(SORT_DIR, slug(sid), "applied.json"))
    lp = os.path.join(STATE_DIR, sid, "log.txt")
    out["log"] = open(lp, encoding="utf-8").read()[-12000:] if os.path.exists(lp) else ""
    return out


def item_file(sid, iid):
    plan = load_plan(sid)
    it = next((x for x in (plan or {}).get("items", []) if x["id"] == iid), None)
    p = (it or {}).get("path")
    if not p or not os.path.isfile(p):
        return None
    real = os.path.realpath(p)
    if not any(real.startswith(os.path.realpath(os.path.join(REPO, d)) + os.sep) for d in ("_Inbox", ".sej-cache")):
        return None
    return real


def thumb(sid, iid, page, px):
    p = item_file(sid, iid)
    if not p:
        return None
    cache = os.path.join(sdir(sid), "thumbs", f"{iid}-{page}-{px}.jpg")
    if not os.path.exists(cache):
        from sorter import evidence
        im = evidence.render(p, util.ext_of(p), page, px)
        if im is None:
            return None
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        im.convert("RGB").save(cache, "JPEG", quality=78)
    return cache


class Handler(BaseHTTPRequestHandler):
    server_version = "sej-admin"

    def log_message(self, fmt, *a):  # quiet
        pass

    def _ok_origin(self):
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            return False   # DNS rebinding: only this machine's own name
        return True

    def _authed(self, q):
        return secrets.compare_digest(self.headers.get("X-Token") or (q.get("t") or [""])[0], TOKEN)

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype=None):
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", "inline")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 1 << 20)

    def do_GET(self):
        if not self._ok_origin():
            return self._send(403, {"error": "forbidden"})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            if not self._authed(q):
                return self._send(403, "Open the link printed in the terminal (it carries this session's key).", "text/plain")
            page = open(PAGE, encoding="utf-8").read().replace("__TOKEN__", html.escape(TOKEN))
            return self._send(200, page, "text/html; charset=utf-8",
                              {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                                          "script-src 'self' 'unsafe-inline'; frame-src 'self'; object-src 'none'"})
        if not self._authed(q):
            return self._send(403, {"error": "forbidden"})
        try:
            m = re.fullmatch(r"/api/subs", u.path)
            if m:
                return self._send(200, overview())
            m = re.fullmatch(r"/api/subs/([a-z0-9]+)", u.path)
            if m:
                return self._send(200, detail(m.group(1)))
            m = re.fullmatch(r"/thumb/([a-z0-9]+)/(f\d+)", u.path)
            if m:
                page = max(1, int((q.get("p") or ["1"])[0]))
                px = 900 if (q.get("big") or [""])[0] else 360
                t = thumb(m.group(1), m.group(2), page, px)
                return self._file(t, "image/jpeg") if t else self._send(404, {"error": "no preview"})
            m = re.fullmatch(r"/file/([a-z0-9]+)/(f\d+)", u.path)
            if m:
                p = item_file(m.group(1), m.group(2))
                if p and util.ext_of(p) in ("pdf", "jpg", "jpeg", "png"):
                    return self._file(p)
                return self._send(404, {"error": "not available"})
            if u.path == "/api/publish-log":
                lp = os.path.join(STATE_DIR, "publish.log")
                return self._send(200, {"log": open(lp, encoding="utf-8").read()[-15000:] if os.path.exists(lp) else ""})
            if u.path == "/api/courses":
                ar = archive()
                return self._send(200, {"courses": sorted(ar.known)})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._ok_origin():
            return self._send(403, {"error": "forbidden"})
        u = urllib.parse.urlparse(self.path)
        if not self._authed({}):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(min(n, 5_000_000)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        try:
            if u.path == "/api/settings":
                cur = settings()
                cur.update({k: bool(v) for k, v in body.items() if k in DEFAULTS})
                save(SETTINGS, cur)
                return self._send(200, cur)
            if u.path == "/api/publish":
                enqueue("publish", None)
                return self._send(200, {"ok": True})
            m = re.fullmatch(r"/api/subs/([a-z0-9]+)/(sort|resort|decisions|approve|reject|ask)", u.path)
            if not m:
                return self._send(404, {"error": "not found"})
            sid, act = m.groups()
            sdir(sid)
            if act == "sort":
                enqueue("prepare", sid)
            elif act == "resort":                                  # throw the plan away and ask the AI again
                if os.path.exists(os.path.join(SORT_DIR, slug(sid), "applied.json")):
                    return self._send(400, {"error": "already applied"})
                for f in ("plan.json", "checkpoint.json"):
                    p = os.path.join(SORT_DIR, slug(sid), f)
                    if os.path.exists(p):
                        os.remove(p)
                set_state(sid, stage="sorting")
                enqueue("prepare", sid)
            elif act == "decisions":
                errs = save_decisions(sid, body)
                if errs:
                    return self._send(400, {"errors": errs})
            elif act == "approve":
                errs = save_decisions(sid, body) if body else {}
                if errs:
                    return self._send(400, {"errors": errs})
                probs = ready_to_apply(sid)
                if probs:
                    return self._send(400, {"error": "; ".join(probs)})
                if body.get("contributor_note"):
                    set_state(sid, contributor_note=util.clean_text(body["contributor_note"], 400))
                enqueue("approve", sid)
            elif act == "reject":
                enqueue("reject", sid, util.clean_text(body.get("note"), 400))
            elif act == "ask":
                note = util.clean_text(body.get("note"), 400)
                if not note:
                    return self._send(400, {"error": "write what you need from the contributor"})
                enqueue("ask", sid, note)
            return self._send(200, {"ok": True})
        except ValueError as e:
            return self._send(400, {"error": str(e)})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    intake.cfg()                                                   # exits with a message if not set up
    os.makedirs(STATE_DIR, exist_ok=True)
    for st in all_states():                                        # a job cut short by a restart
        if st.get("stage") in ("fetching", "sorting", "approving") or st.get("queued"):
            set_state(st["id"], stage="error" if st.get("stage") in ("fetching", "sorting") else st.get("stage"),
                      queued=None, error="interrupted when the admin page stopped; press the button again")
        if st.get("stage") == "publishing":
            set_state(st["id"], stage="applied", error="publishing was interrupted; press Retry publish")
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{a.port}/?t={TOKEN}"
    print(f"Sadaqah-e-Jariyah admin: {url}\n(only this Mac can open it; stop with Ctrl+C)", flush=True)
    if not a.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
