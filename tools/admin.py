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
Your own _Inbox works the same way: browse it on the page, check which files the archive already has, and sort any
folder (credited as you say). New contributions are fetched and sorted automatically every few minutes while the page runs, so they are ready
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
INBOX = os.path.join(REPO, "_Inbox")
CATALOG_FILES = ["catalog/programmes.json", "catalog/sources.json", "catalog/people.json", "catalog/extra-courses.json",
                 "catalog/dupes-ignore.json"]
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
    return state(sid).get("slug") or f"contrib-{sid}"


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
    p = subprocess.Popen(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         env={**os.environ, "PYTHONUNBUFFERED": "1", "HF_HUB_DISABLE_PROGRESS_BARS": "1", "TQDM_DISABLE": "1",
                              **(env or {})})
    out = []
    last = ""
    for line in p.stdout:
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line.rstrip("\n"))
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
    if state(sid).get("kind") == "inbox":
        return job_sort_inbox(sid)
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
        run([PY, "tools/intake.py", "pull", sid, "--skip-links"], log)       # uploaded files, and marks it 'sorting' for the contributor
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
        sort_steps(sid, os.path.relpath(inbox, REPO), credit, " ".join(note), None, log, submission=sid)
    set_state(sid, stage="ready")
    try:
        intake.call(f"/api/admin/submissions/{sid}", "POST", {"status": "in_review"})
    except Exception:  # noqa: BLE001 — the contributor's status is a nicety
        pass
    log("Ready for review")


def sort_steps(sid, rel, credit, note, permission, log, submission=None, rounds=20):
    """sort_inbox.py prepare (budgeted, repeated until PREPARED) then decide (resumes after a failed batch)."""
    cmd = [PY, "tools/sort_inbox.py", "prepare", rel, "--name", slug(sid), "--credit", credit, "--note", (note or "")[:1500],
           "--budget", "600"]
    if permission:
        cmd += ["--permission", permission]
    if submission:
        cmd += ["--submission", submission]
    for _ in range(rounds):
        _, out = run(cmd, log)
        if "PREPARED" in out:
            break
    else:
        raise RuntimeError("preparing the files didn't finish; press Sort again to continue")
    for _ in range(3):
        code, out = run([PY, "tools/sort_inbox.py", "decide", slug(sid), "--jobs", "4"], log, ok_codes=(0, 1),
                        env={"SEJ_BATCH": os.environ.get("SEJ_BATCH") or "8"})   # small batches: progress is saved after each
        if code == 0:
            return
    raise RuntimeError("the AI couldn't decide every file; press Sort again to continue")


def job_sort_inbox(sid):
    """A folder (or file) of your own _Inbox: the same sorting, credited as you say."""
    st = state(sid)
    log = Log(os.path.join(sdir(sid), "log.txt"))
    work = os.path.join(SORT_DIR, slug(sid))
    if os.path.exists(os.path.join(work, "applied.json")):
        set_state(sid, stage="applied")
        return
    if not os.path.exists(os.path.join(work, "plan.json")):
        src = os.path.join(INBOX, st["rel"])
        if not os.path.exists(src) and not os.path.exists(os.path.join(work, "items.json")):
            set_state(sid, stage="error", error=f"_Inbox/{st['rel']} isn't there any more")
            return
        set_state(sid, stage="sorting", error=None)
        log(f"Sorting _Inbox/{st['rel']} (credit: {st.get('credit')})")
        sort_steps(sid, os.path.relpath(src, REPO), st.get("credit") or "", st.get("note"), st.get("permission"), log, rounds=500)
    set_state(sid, stage="ready")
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
    if s.get("kind") != "inbox" and not s.get("told"):
        note = s.get("contributor_note") or (f"{placed} file{'s' if placed != 1 else ''} added to the archive. Thank you!")
        run([PY, "tools/intake.py", "done", sid, change, "--note", note], log)
        set_state(sid, told=True)
    log(f"Applied: {change}")
    enqueue("publish", None)


def job_publish(_sid=None, mode=None):
    """Everything applied but not yet live: upload, build, deploy, commit, push, purge.
    mode 'force' (the Publish site button): also when nothing is pending, e.g. after catalog or site changes made by hand."""
    log = Log(os.path.join(STATE_DIR, "publish.log"))
    subs = [s for s in all_states() if s.get("stage") in ("applied", "publishing")]
    merged = load(DUPES_PENDING, [])                      # change sets of merged duplicates, not yet live
    force = mode == "force"
    if not subs and not merged and not force:
        return
    for s in subs:
        set_state(s["id"], stage="publishing", error=None)
    cfg = settings()
    try:
        log(f"Publishing {', '.join(s['id'] for s in subs) or 'the archive and site as they are'}" + (f" + {len(merged)} duplicate merge(s)" if merged else ""))
        for _ in range(30):
            run([PY, "tools/hf_publish.py", "scan"], log)   # each round: files added meanwhile get checked too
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
            run([npx, "--yes", "wrangler", "pages", "deploy", "_dist-staging", "--project-name", PROJECT, "--branch", "staging"], log)
            run([npx, "--yes", "wrangler", "pages", "deploy", "_dist", "--project-name", PROJECT, "--branch", "production"], log)
        changes = [s["change"] for s in subs if s.get("change")] + merged
        paths = [p for p in CATALOG_FILES + changes if os.path.exists(os.path.join(REPO, p))]
        run(["git", "add", "--"] + paths, log)
        code, _ = run(["git", "diff", "--cached", "--quiet", "--"] + paths, log, ok_codes=(0, 1))
        if code == 1:
            who = ", ".join(sorted({s.get("credit") or "?" for s in subs}))
            kinds = {s.get("kind") or "contrib" for s in subs}
            head = (f"Publish {'contributions' if kinds == {'contrib'} else 'sorted material'} from {who}" if subs else
                    "Merge duplicates" if merged else "Update the catalog")
            msg = (head + "\n\n" + "\n".join(f"- {s['id']}: {s.get('change', '')}" for s in subs) +
                   "".join(f"\n- duplicates merged: {c}" for c in merged) +
                   "\n\nApproved by the maintainer in tools/admin.py.")
            run(["git", "commit", "-q", "-m", msg, "--"] + paths, log)
        if cfg["push"] and (code == 1 or force):
            run(["git", "push"], log, env={"GIT_TERMINAL_PROMPT": "0"})
        for s in subs:
            if s.get("kind") != "inbox":
                try:
                    run([PY, "tools/intake.py", "purge", s["id"]], log)
                except RuntimeError as e:
                    log(f"  purge failed (harmless): {e}")
                inbox = os.path.join(REPO, "_Inbox", f"Contrib-{s['id']}")
                if os.path.isdir(inbox):
                    shutil.rmtree(inbox, ignore_errors=True)
            set_state(s["id"], stage="published", published=now())
        save(DUPES_PENDING, [c for c in load(DUPES_PENDING, []) if c not in merged])
        INDEX.dirty = True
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


# ── your _Inbox ───────────────────────────────────────────────────────────
class InboxIndex:
    """Folder sizes and file counts of _Inbox (Contrib-* and hidden files left out), rebuilt in the background."""

    def __init__(self):
        self.agg, self.kids, self.files, self.built, self.dirty, self.building = {}, {}, {}, 0, True, False

    def build(self):
        with LOCK:
            if self.building:
                return
            self.building = True
        try:
            agg, kids, files = {"": [0, 0]}, {"": []}, {"": []}
            for dp, dns, fns in os.walk(INBOX):
                rel = os.path.relpath(dp, INBOX).replace(os.sep, "/")
                rel = "" if rel == "." else rel
                dns[:] = sorted(d for d in dns if not d.startswith(".") and not (rel == "" and d.startswith("Contrib-")))
                kids[rel] = [f"{rel}/{d}" if rel else d for d in dns]
                fl = []
                for f in fns:
                    if f.startswith(".") or (rel == "" and f.startswith("Contrib-")):
                        continue
                    try:
                        size = os.path.getsize(os.path.join(dp, f))
                    except OSError:
                        continue
                    fl.append((f, size))
                files[rel] = sorted(fl)
                n, b = len(fl), sum(x[1] for x in fl)
                parts = rel.split("/") if rel else []
                for i in range(len(parts) + 1):
                    a = agg.setdefault("/".join(parts[:i]), [0, 0])
                    a[0] += n
                    a[1] += b
            self.agg, self.kids, self.files, self.built, self.dirty = agg, kids, files, now(), False
        finally:
            self.building = False


INDEX = InboxIndex()
CHECKS = os.path.join(STATE_DIR, "checks.json")
SHA_CACHE = os.path.join(STATE_DIR, "inbox-sha.json")
_EARLIER = {"at": 0, "map": {}}


def earlier_sorts():
    """_Inbox path (relative) → the earlier sort that took it (command line or here) and whether it was applied."""
    if time.time() - _EARLIER["at"] < 30:
        return _EARLIER["map"]
    out = {}
    if os.path.isdir(SORT_DIR):
        for name in os.listdir(SORT_DIR):
            d = os.path.join(SORT_DIR, name)
            for f in ("plan.json", "items.json"):
                p = os.path.join(d, f)
                if not os.path.exists(p):
                    continue
                with open(p, encoding="utf-8", errors="replace") as fh:
                    head = fh.read(20000)
                m = re.search(r'"inputs":\s*\[(.*?)\]', head, re.S)
                for x in re.findall(r'"([^"]+)"', m.group(1)) if m else []:
                    x = x.replace("@REPO/", REPO.rstrip("/") + "/")
                    try:
                        inside = os.path.commonpath([os.path.abspath(x), INBOX]) == INBOX
                    except ValueError:
                        inside = False
                    if inside:
                        out[os.path.relpath(x, INBOX).replace(os.sep, "/")] = {
                            "name": name, "applied": os.path.exists(os.path.join(d, "applied.json"))}
                break
    _EARLIER.update(at=time.time(), map=out)
    return out


def inbox_batches():
    """_Inbox path → the newest batch started here for it."""
    out = {}
    for st in sorted(all_states(), key=lambda s: s.get("created") or 0):
        if st.get("kind") == "inbox" and st.get("stage") != "discarded":
            out[st["rel"]] = {"id": st["id"], "stage": st.get("stage"), "error": st.get("error"), "queued": st.get("queued")}
    return out


def safe_rel(rel):
    rel = (rel or "").strip().strip("/")
    p = os.path.realpath(os.path.join(INBOX, rel))
    if os.path.commonpath([p, os.path.realpath(INBOX)]) != os.path.realpath(INBOX) or "/." in "/" + rel:
        raise ValueError("not in _Inbox")
    return rel


def browse(rel):
    rel = safe_rel(rel)
    if INDEX.dirty and not INDEX.building:
        threading.Thread(target=INDEX.build, daemon=True).start()
    if not INDEX.built:
        return {"building": True, "rel": rel, "children": []}
    earlier, batches, checks = earlier_sorts(), inbox_batches(), load(CHECKS, {})

    def info(r, is_dir, n=1, b=0):
        e = earlier.get(r) or next((v for k, v in earlier.items() if r.startswith(k + "/")), None)
        inside = sum(1 for k in earlier if k.startswith(r + "/")) if is_dir else 0
        top = r.split("/")[0]
        return {"rel": r, "name": r.split("/")[-1], "dir": is_dir, "files": n, "bytes": b, "batch": batches.get(r),
                "earlier": e, "earlier_inside": inside, "check": checks.get(r),
                "system": top.startswith("_") or (not is_dir and "/" not in r and r.endswith((".tsv", ".json")))}
    if rel and rel not in INDEX.agg:
        fp = os.path.join(INBOX, rel)
        if os.path.isfile(fp):
            return {"rel": rel, "self": info(rel, False, 1, os.path.getsize(fp)), "children": [], "built": INDEX.built}
        raise ValueError("not found (press Refresh)")
    kids = [info(k, True, *INDEX.agg.get(k, [0, 0])) for k in INDEX.kids.get(rel, [])]
    kids += [info(f"{rel}/{n}" if rel else n, False, 1, b) for n, b in INDEX.files.get(rel, [])]
    return {"rel": rel, "self": info(rel, True, *INDEX.agg.get(rel, [0, 0])) if rel else None, "children": kids,
            "built": INDEX.built, "building": INDEX.building}


def job_check(rel):
    """Which files under an _Inbox path the archive already has, byte for byte (sha256). Cached per file."""
    log = Log(os.path.join(STATE_DIR, "check.log"))
    rel = safe_rel(rel)
    root = os.path.join(INBOX, rel)
    have = {e.get("h") for e in sej.load_state().values() if e.get("h")}
    cache = load(SHA_CACHE, {})
    paths = [root] if os.path.isfile(root) else [os.path.join(dp, f) for dp, _, fs in os.walk(root) for f in fs if not f.startswith(".")]
    res = {"files": 0, "bytes": 0, "have_files": 0, "have_bytes": 0}
    t0 = time.time()
    log(f"Checking {rel or '_Inbox'}: {len(paths)} files")
    for i, p in enumerate(paths, 1):
        try:
            stt = os.stat(p)
        except OSError:
            continue
        key = f"{os.path.relpath(p, INBOX)}|{stt.st_size}|{int(stt.st_mtime)}"
        h = cache.get(key)
        if not h:
            h = cache[key] = util.sha256(p)
        res["files"] += 1
        res["bytes"] += stt.st_size
        if h in have:
            res["have_files"] += 1
            res["have_bytes"] += stt.st_size
        if i % 300 == 0:
            save(SHA_CACHE, cache)
            log(f"  {i}/{len(paths)} files checked ({time.time() - t0:.0f}s)")
    save(SHA_CACHE, cache)
    res["at"] = now()
    with LOCK:
        c = load(CHECKS, {})
        c[rel] = res
        save(CHECKS, c)
    log(f"{rel}: {res['have_files']} of {res['files']} files are already in the archive")


def new_inbox_batch(rel, credit, note, permission):
    rel = safe_rel(rel)
    if not rel or not os.path.exists(os.path.join(INBOX, rel)):
        raise ValueError("pick a folder or file in _Inbox")
    credit = util.clean_text(credit, 120)
    if (credit or "").strip().lower() in ("sej", "sadaqah e jariyah", "sadaqah-e-jariyah", "me", "self", "myself"):
        credit = "Sadaqah-e-Jariyah"                         # material the archive made itself, credited as before
        note = ((note or "") + "\nThese are Sadaqah-e-Jariyah's own notes (made by the archive).").strip()
    if not credit:
        raise ValueError("say who shared it (a person, or a source like 'AMU Cloud'), for the credit")
    import hashlib
    prev = inbox_batches().get(rel)
    if prev and prev["stage"] not in ("published", "discarded"):
        return prev["id"]
    n = 0
    while True:
        sid = "in" + hashlib.sha1(f"{rel}#{n}".encode()).hexdigest()[:12]
        if not os.path.exists(os.path.join(STATE_DIR, sid, "state.json")):
            break
        n += 1
    base = re.sub(r"[^A-Za-z0-9]+", "-", rel.split("/")[-1]).strip("-").lower()[:28] or "inbox"
    set_state(sid, kind="inbox", rel=rel, slug=f"inbox-{base}-{sid[2:8]}", credit=credit,
              note=util.clean_text(note, 1500) or "", permission=util.clean_text(permission, 120) or "", stage="sorting",
              created=now(), error=None)
    enqueue("prepare", sid)
    return sid


def discard(sid):
    st = state(sid)
    if st.get("kind") != "inbox":
        raise ValueError("only inbox batches can be discarded (reject a contribution instead)")
    work = os.path.join(SORT_DIR, slug(sid))
    if os.path.exists(os.path.join(work, "applied.json")):
        raise ValueError("already applied")
    if st.get("queued") or (CURRENT.get("job") or "").endswith(st.get("rel") or "\0"):
        raise ValueError("wait for the running step to finish")
    shutil.rmtree(work, ignore_errors=True)
    set_state(sid, stage="discarded", error=None)


# ── duplicates ────────────────────────────────────────────────────────────
DUPES_REPORT = os.path.join(STATE_DIR, "dupes.json")
DUPES_PENDING = os.path.join(STATE_DIR, "dupes-pending.json")
DUPES_LOG = os.path.join(STATE_DIR, "dupes.log")
FP_STOP = threading.Event()


def job_fingerprint(_sid=None):
    """Page fingerprints for archive files that have none, in 20-minute rounds; then look for duplicates."""
    import pagehash
    log = Log(DUPES_LOG)
    FP_STOP.clear()
    left = pagehash.run(budget=1200, log=log)
    if left and not FP_STOP.is_set():
        enqueue("fingerprint", None, "archive")
        return
    job_dupfind()


def job_dupfind(_sid=None, *_):
    import dupes
    log = Log(DUPES_LOG)
    rep = dupes.find(log=log)
    rep["at"] = now()
    save(DUPES_REPORT, rep)


def _pedia_last(g, identical):
    """Members are best first. Unless the copies are identical, never suggest keeping an AMU Pedia (watermarked) copy
    when another one exists; its credit still merges onto the kept copy."""
    ms = g["members"]
    if not identical:
        ms.sort(key=lambda m: m.get("pedia", False))         # stable: best non-Pedia copy first
    if ms and (g.get("keep") not in {m["p"] for m in ms} or not identical):
        g["keep"] = ms[0]["p"]


def dupes_view():
    import pagehash
    rep = load(DUPES_REPORT, {})
    st = sej.load_state()
    kinds = {p for p, e in st.items() if not e.get("link") and p.rsplit(".", 1)[-1].lower() in pagehash.KINDS}
    try:
        have = sum(1 for p in kinds if st[p].get("h") in _fp_hashes())
    except Exception:  # noqa: BLE001
        have = 0
    gone_now = {p for p in (rep.get("removed") or [])}
    for g in rep.get("groups", []):                         # drop what was merged or ignored since the report
        g["members"] = [m for m in g["members"] if m["p"] in st and m["p"] not in gone_now]
    import dupes as _d
    for g in rep.get("groups", []):                         # credits as they are now (a merge may have changed them)
        for m in g["members"]:
            meta = st[m["p"]].get("meta") or {}
            m["credit"] = meta.get("credit", "")
            m["pedia"] = _d.is_pedia(m["p"], meta)          # a merge can bring in an AMU Pedia credit
        _pedia_last(g, g["kind"] == "identical")

    def settled(g):                                          # one copy per course left, all sharing every credit
        if g["same_course"]:
            return False
        if len({_d.course_of(m["p"]) for m in g["members"]}) != len(g["members"]):
            return False
        return len({frozenset(x.strip() for x in m["credit"].split(",") if x.strip()) for m in g["members"]}) == 1
    rep["groups"] = [g for g in rep.get("groups", []) if len(g["members"]) > 1 and not settled(g)]
    rep["contained"] = [x for x in rep.get("contained", []) if x["small"]["p"] in st and x["big"]["p"] in st]
    rep["similar"] = [x for x in rep.get("similar", []) if x["a"]["p"] in st and x["b"]["p"] in st]
    for x in rep["similar"]:
        for side in ("a", "b"):
            x[side]["pedia"] = _d.is_pedia(x[side]["p"], st[x[side]["p"]].get("meta") or {})
        if x.get("keep") and (x["a"] if x["keep"] == x["a"]["p"] else x["b"])["pedia"]:
            other = x["b"] if x["keep"] == x["a"]["p"] else x["a"]
            if not other["pedia"]:
                x["keep"] = other["p"]
    lp = DUPES_LOG
    return {**rep, "fingerprintable": len(kinds), "fingerprinted": have, "pending": load(DUPES_PENDING, []),
            "log": open(lp, encoding="utf-8").read()[-6000:] if os.path.exists(lp) else ""}


_FPH = {"at": 0, "set": set()}


def _fp_hashes():
    import pagehash
    try:
        mt = os.path.getmtime(pagehash.CACHE)
    except OSError:
        return set()
    if _FPH["at"] != mt:
        _FPH.update(at=mt, set=set(pagehash.load_cache()))
    return _FPH["set"]


def dupes_merge(groups, per_course=None, safe_only=False):
    """groups: [{"keep": path, "others": [paths]}], or per_course: [paths] of a group spread over several courses
    (one copy kept in each, all sharing every credit) → one change set; publishing follows."""
    import dupes
    credit_all = None
    if per_course:
        clean, credit_all = dupes.per_course(per_course)
    else:
        clean = [(g["keep"], [p for p in g.get("others") or [] if p != g["keep"]]) for g in groups or [] if g.get("keep")]
    if safe_only:                     # 'Merge all': only groups the last check found identical or differing in metadata only
        ok = [frozenset(m["p"] for m in g["members"]) for g in load(DUPES_REPORT, {}).get("groups", [])
              if g.get("safe") and g.get("same_course")]
        clean = [(k, o) for k, o in clean if any(frozenset([k, *o]) <= s for s in ok)]
        if not clean:
            raise ValueError("nothing safe to merge; press Find duplicates first")
    path = dupes.merge(clean, note=f"{len(clean)} group(s) of duplicates merged in the admin page", log=Log(DUPES_LOG),
                       credit_all=credit_all)
    if not path:
        raise ValueError("nothing to merge (already merged?)")
    with LOCK:
        save(DUPES_PENDING, load(DUPES_PENDING, []) + [os.path.relpath(path, REPO)])
        rep = load(DUPES_REPORT, {})
        rep["removed"] = sorted(set(rep.get("removed") or []) | {p for _, o in clean for p in o})
        save(DUPES_REPORT, rep)
    enqueue("publish", None)
    return os.path.relpath(path, REPO)


def dupes_ignore(members):
    import dupes
    st = sej.load_state()
    ms = [{"p": p, "h": st[p].get("h")} for p in members if p in st]
    if len(ms) < 2:
        raise ValueError("pick at least two files")
    with LOCK:
        dupes.save_ignore(dupes.load_ignore() | dupes.ignore_keys(ms))
        rep = load(DUPES_REPORT, {})
        keys = set(members)
        rep["groups"] = [g for g in rep.get("groups", []) if not keys >= {m["p"] for m in g["members"]}]
        rep["similar"] = [x for x in rep.get("similar", []) if {x["a"]["p"], x["b"]["p"]} != keys]
        rep["contained"] = [x for x in rep.get("contained", []) if {x["small"]["p"], x["big"]["p"]} != keys]
        save(DUPES_REPORT, rep)


def archive_thumb(p, page=1, px=360):
    st = sej.load_state()
    e = st.get(p)
    lp = os.path.join(REPO, p)
    if not e or e.get("link") or not os.path.isfile(lp):
        return None
    cache = os.path.join(STATE_DIR, "athumbs", f"{(e.get('h') or 'x')[:24]}-{page}-{px}.jpg")
    if not os.path.exists(cache):
        from sorter import evidence
        try:
            im = evidence.render(lp, util.ext_of(lp), page, px)
        except Exception:  # noqa: BLE001
            return None
        if im is None:
            return None
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        im.convert("RGB").save(cache, "JPEG", quality=78)
    return cache


# ── one worker, one job at a time (the steps share the repo, the catalog and the network) ──
JOBS = queue.Queue()
PENDING = set()
CURRENT = {"job": None, "since": None}


def enqueue(kind, sid, *args):
    key = (kind, sid or (args[0] if args else None))
    with LOCK:
        if key in PENDING:
            return False
        PENDING.add(key)
        if sid:
            set_state(sid, queued=kind)
    JOBS.put((kind, sid, args))
    return True


def worker():
    fns = {"prepare": job_prepare, "approve": job_approve, "publish": job_publish, "reject": job_reject, "ask": job_ask,
           "check": lambda _sid, rel: job_check(rel), "fingerprint": lambda _sid, *_: job_fingerprint(),
           "dupfind": lambda _sid, *_: job_dupfind()}
    while True:
        kind, sid, args = JOBS.get()
        with LOCK:
            PENDING.discard((kind, sid or (args[0] if args else None)))
            CURRENT.update(job=f"{kind} {(state(sid).get('rel') or sid) if sid else (args[0] if args else '')}".strip(), since=now())
        try:
            if sid:
                set_state(sid, queued=None)
            fns[kind](sid, *args)
        except Exception as e:  # noqa: BLE001
            msg = str(e) or type(e).__name__
            path = os.path.join(sdir(sid), "log.txt") if sid else os.path.join(
                STATE_DIR, {"check": "check.log", "fingerprint": "dupes.log", "dupfind": "dupes.log"}.get(kind, "publish.log"))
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
            if sid:
                SUB_CACHE.pop(sid, None)
            KICK.set()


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


_ARCH = {"key": None, "obj": None}


def archive():
    """The catalog as the sorter sees it; rebuilt only when the catalog changed (a change set, programmes.json…)."""
    key = []
    for f in ("catalog/changes", "catalog/base.jsonl", "catalog/programmes.json", "catalog/extra-courses.json"):
        try:
            key.append(os.stat(os.path.join(REPO, f)).st_mtime_ns)
        except OSError:
            key.append(0)
    with LOCK:
        if _ARCH["key"] != key:
            _ARCH.update(key=key, obj=courses.Archive(REPO, sej.load_state(), sej, rules, local_root=REPO))
        return _ARCH["obj"]


def mark_joined(items):
    """How many later pages each placed photo carries (shown on the review page; joined into one PDF when applied)."""
    n = {}
    for it in items:
        o = it.get("outcome") or {}
        if o.get("action") == "page":
            n[o.get("of")] = n.get(o.get("of"), 0) + 1
    for it in items:
        it["_joined"] = n.get(it["id"], 0)
    return items


def view_item(it):
    o = it.get("outcome") or {}
    i = it.get("info") or {}
    path = it.get("path") or ""
    return {"id": it["id"], "src": it["src"], "ext": it.get("ext"), "size": it.get("size") or 0, "pages": i.get("pages"),
            "parent": it.get("parent"), "viewable": bool(path) and os.path.exists(path) and util.ext_of(path) in ("pdf", "jpg", "jpeg", "png"),
            "action": o.get("action"), "path": o.get("path"), "reason": o.get("reason"), "confidence": o.get("confidence"),
            "flags": o.get("flags") or [], "meta": o.get("meta") or {}, "target": o.get("target") or o.get("of"),
            "category": o.get("category"), "suggested": o.get("suggested"), "held": bool(o.get("held")),
            "new_course": (o.get("new_course") or {}).get("path"), "convert_to": o.get("convert_to"),
            "page": o.get("page"), "joined": it.get("_joined", 0)}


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
MISSING = []
PAGE = os.path.join(HERE, "admin.html")


SUBS = {"rows": [], "online": None, "at": 0}
SUB_CACHE = {}                 # id → (time, full record)
KICK = threading.Event()


def subs_loop():
    """The intake is far away (seconds per request from India): fetch the list here, every 20 s or when kicked,
    so the page never waits on it."""
    while True:
        try:
            SUBS.update(rows=intake.call("/api/admin/submissions")["submissions"], online=True, at=time.time())
            for row in SUBS["rows"]:                 # records fetched ahead, so opening one doesn't wait on the network
                hit = SUB_CACHE.get(row["id"])
                if not hit or hit[1].get("status") != row.get("status"):
                    try:
                        SUB_CACHE[row["id"]] = (time.time(), intake.call(f"/api/admin/submissions/{row['id']}"))
                    except Exception:  # noqa: BLE001
                        break
        except Exception:  # noqa: BLE001
            SUBS.update(online=False, at=time.time())
        KICK.wait(20)
        KICK.clear()


def sub_record(sid, max_age=600):
    """A contribution's full record, cached; refreshed in the background when older than max_age."""
    hit = SUB_CACHE.get(sid)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]

    def fetch():
        try:
            SUB_CACHE[sid] = (time.time(), intake.call(f"/api/admin/submissions/{sid}"))
        except Exception:  # noqa: BLE001
            pass
    if hit:
        threading.Thread(target=fetch, daemon=True).start()
        return hit[1]
    fetch()
    return (SUB_CACHE.get(sid) or (0, {}))[1]


def overview():
    subs, online = SUBS["rows"], SUBS["online"]
    local = {s["id"]: s for s in all_states()}
    rows = []
    for s in subs:
        st = local.pop(s["id"], {})
        rows.append({"id": s["id"], "kind": "contrib", "status": s["status"], "created": s["created"] // 1000, "bytes": s.get("total_bytes") or 0,
                     "credit": nice_name(s.get("credit")) or "anonymous", "hint": s.get("course_hint") or "",
                     "stage": st.get("stage") or ("published" if s["status"] == "published" else
                                                  "rejected" if s["status"] in ("rejected", "abandoned") else "new"),
                     "queued": st.get("queued"), "error": st.get("error")})
    for st in local.values():                                     # your inbox batches, and contributions gone from the intake list
        if st.get("stage") == "discarded":
            continue
        inbox = st.get("kind") == "inbox"
        rows.append({"id": st["id"], "kind": "inbox" if inbox else "contrib", "status": "?", "created": st.get("created") or st.get("updated", 0),
                     "bytes": INDEX.agg.get(st.get("rel"), [0, 0])[1] if inbox else 0, "credit": st.get("credit", ""),
                     "hint": st.get("rel", "") if inbox else "", "stage": st.get("stage"), "queued": st.get("queued"), "error": st.get("error")})
    with LOCK:
        cur = dict(CURRENT)
        waiting = sorted(f"{k} {s or ''}".strip() for k, s in PENDING)
    return {"subs": rows, "online": online, "job": cur, "waiting": waiting, "settings": settings(), "missing": MISSING}


def detail(sid):
    sub = {}
    st = state(sid)
    if st.get("kind") == "inbox":
        sub = {"credit": st.get("credit"), "course_hint": None, "context": st.get("note"), "links": [],
               "created": (st.get("created") or 0) * 1000, "files": []}
    else:
        sub = sub_record(sid)
    plan = load_plan(sid)
    out = {"id": sid, "state": st, "sub": {k: sub.get(k) for k in ("credit", "course_hint", "context", "links", "status", "created", "note")},
           "files": [{"name": f.get("name"), "size": f.get("size")} for f in sub.get("files") or []]}
    out["sub"]["credit"] = nice_name(out["sub"].get("credit"))
    if st.get("kind") == "inbox":
        a = INDEX.agg.get(st["rel"])
        if a is None:                                         # a single file, not a folder
            fp = os.path.join(INBOX, st["rel"])
            a = [1, os.path.getsize(fp)] if os.path.isfile(fp) else [len((plan or {}).get("items") or []), 0]
        out["inbox"] = {"rel": st["rel"], "permission": st.get("permission"), "files": a[0], "bytes": a[1]}
    if plan:
        ar = archive()
        out["items"] = [view_item(it) for it in mark_joined(plan["items"])]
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
        try:
            im = evidence.render(p, util.ext_of(p), page, px)
        except Exception:  # noqa: BLE001 — no pdftoppm (brew install poppler), or a broken file: no preview
            return None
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
            m = re.fullmatch(r"/api/subs/([a-z0-9]+)/log", u.path)
            if m:
                st = state(m.group(1))
                lp = os.path.join(sdir(m.group(1)), "log.txt")
                return self._send(200, {"stage": st.get("stage"), "error": st.get("error"), "queued": st.get("queued"),
                                        "log": open(lp, encoding="utf-8").read()[-12000:] if os.path.exists(lp) else ""})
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
            if u.path == "/api/inbox":
                return self._send(200, browse((q.get("path") or [""])[0]))
            if u.path == "/api/check-log":
                lp = os.path.join(STATE_DIR, "check.log")
                return self._send(200, {"log": open(lp, encoding="utf-8").read()[-8000:] if os.path.exists(lp) else ""})
            if u.path == "/api/dupes":
                return self._send(200, dupes_view())
            m = re.fullmatch(r"/athumb", u.path)
            if m:
                t = archive_thumb((q.get("p") or [""])[0], max(1, int((q.get("pg") or ["1"])[0])), 900 if (q.get("big") or [""])[0] else 360)
                return self._file(t, "image/jpeg") if t else self._send(404, {"error": "no preview"})
            if u.path == "/afile":
                p = (q.get("p") or [""])[0]
                if p in sej.load_state() and os.path.isfile(os.path.join(REPO, p)) and util.ext_of(p) in ("pdf", "jpg", "jpeg", "png"):
                    return self._file(os.path.join(REPO, p))
                return self._send(404, {"error": "not available"})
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
            if u.path == "/api/inbox/sort":
                sid = new_inbox_batch(body.get("rel"), body.get("credit"), body.get("note"), body.get("permission"))
                return self._send(200, {"id": sid})
            if u.path == "/api/inbox/check":
                enqueue("check", None, safe_rel(body.get("rel")))
                return self._send(200, {"ok": True})
            if u.path == "/api/inbox/refresh":
                INDEX.dirty = True
                threading.Thread(target=INDEX.build, daemon=True).start()
                return self._send(200, {"ok": True})
            if u.path == "/api/dupes/fingerprint":
                enqueue("fingerprint", None, "archive")
                return self._send(200, {"ok": True})
            if u.path == "/api/dupes/stop":
                FP_STOP.set()
                return self._send(200, {"ok": True})
            if u.path == "/api/dupes/find":
                enqueue("dupfind", None, "archive")
                return self._send(200, {"ok": True})
            if u.path == "/api/dupes/merge":
                return self._send(200, {"change": dupes_merge(body.get("groups"), body.get("per_course"), bool(body.get("safe_only")))})
            if u.path == "/api/dupes/ignore":
                dupes_ignore(body.get("members") or [])
                return self._send(200, {"ok": True})
            if u.path == "/api/publish":
                enqueue("publish", None, *(["force"] if body.get("force") else []))
                return self._send(200, {"ok": True})
            m = re.fullmatch(r"/api/subs/([a-z0-9]+)/(sort|resort|decisions|approve|reject|ask|discard)", u.path)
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
            elif act == "discard":
                discard(sid)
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


TOOLS = {"pdftotext": "poppler", "pdftoppm": "poppler", "pdfinfo": "poppler", "tesseract": "tesseract",
         "soffice": "--cask libreoffice", "ffmpeg": "ffmpeg"}


def missing_tools():
    """Programs the sorter calls: without poppler it can't read PDFs at all (text, pages, previews)."""
    return sorted({pkg for t, pkg in TOOLS.items() if not shutil.which(t)})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    intake.cfg()                                                   # exits with a message if not set up
    miss = missing_tools()
    if miss:
        print("\n  WARNING: the sorter needs programs this Mac doesn't have. Install them first:\n"
              f"    brew install {' '.join(m for m in miss if not m.startswith('--'))}"
              + "".join(f"\n    brew install {m}" for m in miss if m.startswith("--")) +
              "\n  Without poppler the AI can't read PDFs (it sorts them nearly blind) and previews are blank.\n", flush=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    for st in all_states():                                        # a job cut short by a restart
        if st.get("stage") in ("fetching", "sorting", "approving"):
            applied = os.path.exists(os.path.join(SORT_DIR, st.get("slug") or f"contrib-{st['id']}", "applied.json"))
            set_state(st["id"], stage="error" if st.get("stage") in ("fetching", "sorting") else ("applied" if applied else "ready"),
                      queued=None, error="interrupted when the admin page stopped; press the button again")
        elif st.get("queued"):                                     # waiting, not started: nothing was lost
            set_state(st["id"], queued=None)
        if st.get("stage") == "publishing":
            set_state(st["id"], stage="applied", error="publishing was interrupted; press Retry publish")
    MISSING[:] = miss
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=INDEX.build, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=subs_loop, daemon=True).start()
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
