import os
"""Every decision the agent makes is checked here before it counts. Claude proposes; code decides."""
import re

from . import util

ACTIONS = ("place", "duplicate", "twin", "page", "link", "reject", "review")
REJECT_CATEGORIES = ("copyright", "personal_data", "not_study_material", "out_of_scope", "unreadable", "format", "still_due")
YEAR_RE = re.compile(r"^(19|20)\d\d-\d\d$")
BRANCH_LEVEL = ("_General-PYQs", "_Curriculum")


_REG = None


def registry():
    """One registry per run; new teachers join it provisionally so later batches reuse the same spelling."""
    global _REG
    if _REG is None:
        from . import people
        _REG = people.Registry()
    return _REG


def describe_meta(d, it, course_path):
    """professor (canonical from the teacher registry), author, source, title, summary, kind. Returns (meta, flags)."""
    meta, flags = {}, []
    for k in ("author", "source"):
        v = util.clean_text(d.get(k), 60)
        if v and not re.fullmatch(r"(?i)(admin|administrator|user|owner|dell|hp|lenovo|asus|acer|windows user|microsoft|unknown|"
                                  r"pc|laptop|me|student|teacher|camscanner|adobe)\W*\w{0,3}", v):
            meta[k] = v
    prof = util.clean_text(d.get("professor"), 60)
    if prof:
        import rules  # tools/ is on sys.path when the sorter runs
        course = rules.course_prefix(course_path)
        reg = registry()
        hit = reg.match(prof, course=course)
        if hit:
            meta["professor"] = hit["name"]
            if hit.get("provisional"):
                flags.append(f"new teacher: {hit['name']}")
        else:
            if prof.islower() or prof.isupper():          # "sana ur rahman" → "Sana ur Rahman"
                prof = " ".join(w if w in ("ul", "ur", "al", "ud", "bin") else w.capitalize() for w in prof.lower().split())
            if re.match(r"(?i)^dr\s", prof):
                prof = "Dr. " + prof[3:].strip()
            meta["professor"] = prof
            flags.append(f"new teacher: {prof}")
            reg.add(prof, course=course)["provisional"] = True
    title = util.clean_text(d.get("title"), 90)
    if title:
        meta["title"] = title
    summ = util.clean_text(d.get("summary"), 220)
    if summ:
        meta["summary"] = summ
    kind = (it.get("profile") or {}).get("kind")
    if kind and kind not in ("other",):
        meta["kind"] = kind
    return meta, flags


class Context:
    def __init__(self, archive, rules, items, permission=None):
        self.archive, self.rules, self.permission = archive, rules, permission
        self.items = {it["id"]: it for it in items}
        self.taken = set(archive.state)
        self.new_courses = {}   # course path → proposal accepted earlier in this upload (newcourse.py)
        for it in items:        # resuming: proposals already recorded on decided files
            nc = (it.get("outcome") or {}).get("new_course")
            if isinstance(nc, dict) and nc.get("path"):
                self.new_courses.setdefault(nc["path"], nc)

    def check(self, d):
        """Return (outcome, None) or (None, error message the agent can act on)."""
        if not isinstance(d, dict):
            return None, "each decision must be an object"
        it = self.items.get(d.get("id"))
        if not it:
            return None, f"unknown id {d.get('id')!r}"
        if it.get("outcome") and not it["outcome"].get("by_agent"):
            return None, f"{it['id']} was already settled ({it['outcome']['action']}); leave it"
        action = d.get("action")
        if action not in ACTIONS:
            return None, f"action must be one of {', '.join(ACTIONS)}"
        reason = util.clean_text(d.get("reason"), 300)
        conf = d.get("confidence")
        conf = float(conf) if isinstance(conf, (int, float)) else None
        base = {"action": action, "reason": reason, "by_agent": True}
        if conf is not None:
            base["confidence"] = max(0.0, min(1.0, conf))
        flags = [util.clean_text(f, 60) for f in (d.get("flags") or []) if isinstance(f, str)][:4]
        if flags:
            base["flags"] = flags

        if action == "place":
            return self._place(it, d, base)
        if action == "duplicate":
            t = str(d.get("of") or "").strip()
            if t not in self.archive.state:
                return None, f"'{t}' is not a file in the archive (use the exact path from list_course or similar)"
            return {**base, "target": t}, None
        if action == "twin":
            t = str(d.get("of") or "").strip()
            if t not in self.items or t == it["id"]:
                return None, "twin needs 'of': the id of the other file in this upload that should be kept"
            return {**base, "of": t}, None
        if action == "page":
            t = str(d.get("of") or "").strip()
            try:
                n = int(d.get("page"))
            except (TypeError, ValueError):
                n = 0
            if t not in self.items or t == it["id"] or n < 2:
                return None, ("page needs 'of' (the id of page 1 of the same paper in this upload, which you place) and "
                              "'page' (this file's page number, 2 or more)")
            return {**base, "of": t, "page": n}, None
        if action == "reject":
            cat = d.get("category")
            if cat not in REJECT_CATEGORIES:
                return None, f"reject needs a category: {', '.join(REJECT_CATEGORIES)}"
            if cat == "copyright" and self.permission:
                return None, (f"this upload carries permission ({self.permission}); place books under Books-and-Resources "
                              "instead of rejecting them for copyright")
            if not reason:
                return None, "say why in 'reason' (the contributor sees it)"
            return {**base, "category": cat}, None
        if action == "review":
            if not reason:
                return None, "say what a person needs to check in 'reason'"
            sugg = {}
            if d.get("folder") and d.get("name"):
                sugg = {"suggested": f"{str(d['folder']).strip('/')}/{d['name']}"}
            return {**base, **sugg}, None
        if action == "link":
            if it["ext"] != "url":
                return None, "only link inputs can be recorded as links"
            folder = str(d.get("folder") or "").strip().strip("/")
            title = util.clean_text(d.get("name") or d.get("title"), 120)
            if not title:
                return None, "a link needs a short title in 'name'"
            err = self._folder_ok(folder)
            if err:
                return None, err
            return {**base, "folder": folder, "title": title, "url": it["url"]}, None
        return None, "unhandled action"

    def _branch_exists(self, branch):
        """A programme/branch folder the archive has (or that this upload proposes): _Curriculum and _General-PYQs
        may only be filled where one exists."""
        if any(p.startswith(branch + "/") for p in self.archive.known) or \
                any(p.get("branch") == branch for p in self.archive.pg.get("programmes", [])):
            return True
        return any((r.get("new_programme") or {}).get("branch") == branch or r["path"].startswith(branch + "/")
                   for r in self.new_courses.values())

    def _folder_ok(self, folder):
        parts = folder.split("/")
        k = self.rules.umbrella_depth(parts)
        if len(parts) == k + 2 and parts[k + 1] in BRANCH_LEVEL:
            if not self._branch_exists("/".join(parts[:k + 1])):
                return f"{'/'.join(parts[:k + 1])} isn't a programme folder in the archive"
            return None
        err = self.rules.check_destination(folder, "x.pdf", "pdf", self.archive.known)
        return err

    def _place(self, it, d, base):
        folder = str(d.get("folder") or "").strip().strip("/")
        name = str(d.get("name") or "").strip()
        if "." not in name:
            name = f"{name}.{it['ext']}"
        name = re.sub(r"^(Experiment|Tutorial|Assignment|Z_Tutorial|Z_Assignment)-0+(\d)", r"\1-\2", name)   # Experiment-2, not -02
        ext = util.ext_of(name)
        target_ext = it["ext"]
        # .md/.txt outside a lab's Records are published as PDF (converted when applied)
        if it["ext"] in ("md", "txt") and not folder.endswith("/Records"):
            target_ext = "pdf"
        if ext != target_ext:
            return None, f"the name must end in .{target_ext}"
        bp = folder.split("/")
        bk = self.rules.umbrella_depth(bp)
        if len(bp) == bk + 2 and bp[bk + 1] in BRANCH_LEVEL and not self._branch_exists("/".join(bp[:bk + 1])):
            return None, (f"{'/'.join(bp[:bk + 1])} isn't a programme folder in the archive; place the file in a course "
                          "(proposing it with new_course if needed), or choose review")
        course_path = self.rules.course_prefix(folder)
        new_rec = None
        if course_path not in self.archive.known and (d.get("new_course") or course_path in self.new_courses):
            from . import newcourse
            if course_path in self.new_courses:
                new_rec = self.new_courses[course_path]
            else:
                new_rec, err = newcourse.check(d["new_course"], course_path, self.archive, self.rules, self.new_courses)
                if err:
                    return None, err
        err = self.rules.check_destination(folder, name, target_ext, self.archive.known,
                                           set(self.new_courses) | ({course_path} if new_rec else set()))
        if err:
            parts = folder.split("/")
            k = self.rules.umbrella_depth(parts)
            if not (len(parts) == k + 2 and parts[k + 1] in BRANCH_LEVEL and self.rules.FILENAME_RE.match(name)):
                hint = ""
                if "doesn't exist" in err:
                    hint = (" — use find_courses to get the exact course path; if the course really isn't in the archive "
                            "and the file shows which AMU course it is, place it with new_course (see the rules)")
                return None, err + hint
        err = self.rules.check_format(folder, name)
        if err:
            return None, err
        meta, flags = describe_meta(d, it, folder)
        stem = re.sub(r"[^a-z]", "", name.rsplit(".", 1)[0].lower())
        for k in ("author", "professor"):
            for w in re.sub(r"(?i)\b(prof|dr|mr|ms|md|mohd|sir)\b\.?", " ", meta.get(k, "")).split():
                if len(w) >= 4 and w.lower() in stem:
                    return None, f"don't put a person's name ({meta[k]}) in the file name; it is kept in '{k}'"
        if flags:
            base["flags"] = (base.get("flags", []) + flags)[:6]
        y = str(d.get("year") or "").strip()
        if y:
            if not YEAR_RE.match(y):
                return None, "year must look like 2024-25"
            meta["year"] = y
        path = self.rules.unique_path(f"{folder}/{name}", self.taken)
        prev = (it.get("outcome") or {}).get("path")
        if prev and prev != path:
            self.taken.discard(prev)
        self.taken.add(path)
        out = {**base, "path": path, "meta": meta}
        if new_rec:
            self.new_courses.setdefault(course_path, new_rec)
            out["new_course"] = new_rec
            out["flags"] = (["new course"] + [f for f in out.get("flags", []) if f != "new course"])[:6]
        if target_ext != it["ext"]:
            out["convert_to"] = target_ext
        return out, None


def resolve_twins(items):
    """A twin of a twin points at the file that is actually kept; a twin of a rejected file is rejected the same way."""
    by = {it["id"]: it for it in items}
    for it in items:
        o = it.get("outcome") or {}
        seen = set()
        while o.get("action") == "twin" and o.get("of") in by and o["of"] not in seen:
            seen.add(o["of"])
            other = by[o["of"]].get("outcome") or {}
            if other.get("action") == "twin":
                o["of"] = other["of"]
                continue
            if other.get("action") in ("reject", "ignored"):
                it["outcome"] = {**other, "reason": f"same as {o['of']}: {other.get('reason', '')}", "auto": True}
            break


def attach_pages(items):
    """Photos that are later pages of one paper (action 'page') are joined to the placed page 1: that item gets
    outcome['pages'] = [its own id, page 2 id, …] and a .pdf destination, so the paper is published as one PDF.
    Pages whose page 1 is not placed go to review with it."""
    by = {it["id"]: it for it in items}
    groups = {}
    for it in items:
        o = it.get("outcome") or {}
        if o.get("action") == "page":
            groups.setdefault(o.get("of"), []).append(it)
    for first, pages in groups.items():
        head = by.get(first)
        ho = (head or {}).get("outcome") or {}
        if not head or ho.get("action") != "place":
            for p in pages:
                p["outcome"] = {"action": "review", "reason": f"a later page of {first}, which is not placed", "auto": True}
            continue
        pages.sort(key=lambda p: p["outcome"].get("page", 0))
        ho["pages"] = [first] + [p["id"] for p in pages]
        meta = ho.get("meta") or {}
        if meta.get("title"):                          # the PDF is the whole paper, not its page 1
            meta["title"] = re.sub(r"\s*[·,(-]*\s*page 1\b\)?", "", meta["title"], flags=re.I).strip(" ·,-")
        root, ext = os.path.splitext(ho["path"])
        if ext.lower() != ".pdf":
            ho["path"] = root + ".pdf"


PAPER_NO = re.compile(r"\((\d{4})(?:\s*/\s*\d{4})*\)")
IMAGE_EXT = ("jpg", "jpeg", "png", "webp")


def join_by_paper_number(items):
    """AMU exam papers print a paper number, e.g. (8423) or (8314/8315), at the top of every page. Photos in one upload
    placed separately but carrying the same number are pages of one paper: the one with the paper's header (or the first
    in the upload) stays placed and the others become its pages, in upload order. Catches pages the AI decided in a
    different batch from page 1."""
    groups = {}
    for it in items:
        o = it.get("outcome") or {}
        if o.get("action") not in ("place", "page") or it.get("ext") not in IMAGE_EXT:
            continue
        head = (it.get("info") or {}).get("ocr", "")[:400]
        m = PAPER_NO.search(head)
        if m:
            groups.setdefault(m.group(1), []).append(it)
    for no, group in groups.items():
        placed = [it for it in group if it["outcome"]["action"] == "place"]
        if len(placed) < 2:
            continue
        ocr = lambda it: (it.get("info") or {}).get("ocr", "")[:600].upper()  # noqa: E731
        heads = [it for it in placed if "EXAMINATION" in ocr(it) or "MAXIMUM MARKS" in ocr(it)]
        if len(heads) > 1:                                # two headers: two papers (or a repeat) — leave it to a person
            continue
        first = heads[0] if heads else placed[0]
        rest = [it for it in group if it is not first]
        order = {it["id"]: i for i, it in enumerate(items)}
        rest.sort(key=lambda it: order[it["id"]])
        for n, it in enumerate(rest, 2):
            it["outcome"] = {"action": "page", "of": first["id"], "page": n, "auto": True,
                             "reason": f"page {n} of paper ({no}): the same paper number is printed on {first['id']}"}
