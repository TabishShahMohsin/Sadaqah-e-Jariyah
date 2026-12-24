"""The text of every course's syllabus in the archive (<course>/Syllabus/*.pdf), so the sorter can check that a
file's topic is really taught in a course and in which unit. Cached by file hash in .sej-cache/syllabus-text.json."""
import json, os, re, logging, threading

CACHE = os.path.join(".sej-cache", "syllabus-text.json")
STOP = set("the and of in for to a an on with by from its their as at is are be or into using".split())


class Syllabi:
    def __init__(self, repo, state, known):
        self.repo = repo
        self.path = os.path.join(repo, CACHE)
        try:
            self.cache = json.load(open(self.path, encoding="utf-8"))
        except (OSError, ValueError):
            self.cache = {}
        self.by_course = {}
        for p, e in state.items():
            m = re.match(r"(.+?)/Syllabus/[^/]+\.pdf$", p)
            if m and m.group(1) in known:
                self.by_course.setdefault(m.group(1), []).append((p, e.get("h")))
        self.dirty, self.unsaved = False, 0

    def text(self, course):
        out = []
        for p, h in sorted(self.by_course.get(course, []), key=lambda x: ("_Syllabus" not in x[0], x[0])):
            if h not in self.cache:
                full = os.path.join(self.repo, p)
                t = ""
                if os.path.exists(full):
                    try:
                        from pypdf import PdfReader
                        logging.disable(logging.WARNING)
                        t = " ".join((pg.extract_text() or "") for pg in PdfReader(full).pages[:6])
                    except Exception:  # noqa: BLE001
                        t = ""
                self.cache[h] = re.sub(r"\s+", " ", t)[:6000]
                self.dirty = True
                self.unsaved += 1
                if self.unsaved >= 60:                     # a run cut short keeps what it read
                    self.save()
            if self.cache.get(h):
                out.append(self.cache[h])
        return "\n".join(out)

    def save(self):
        if self.dirty:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            try:                                           # several sorters run side by side: add to what they saved
                with open(self.path, encoding="utf-8") as fh:
                    self.cache = {**json.load(fh), **self.cache}
            except (OSError, ValueError):
                pass
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(dict(self.cache), fh)
            os.replace(tmp, self.path)
            self.dirty, self.unsaved = False, 0

    def find(self, query, within=None, limit=8):
        """Courses whose syllabus mentions the query's words, best first, with the matching unit."""
        words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in STOP and len(w) > 2]
        if not words:
            return []
        hits = []
        for c in self.by_course:
            if within and not c.startswith(within):
                continue
            t = self.text(c).lower()
            if not t:
                continue
            score = sum(1 for w in words if w in t) / len(words)
            if score < 0.5:
                continue
            exact = query.lower() in t
            unit = ""
            i = t.find(words[0])
            if i >= 0:
                m = list(re.finditer(r"unit[\s\-–:]*([ivx\d]+)", t[:i]))
                unit = ("Unit " + m[-1].group(1).upper()) if m else ""
            hits.append((exact, score, c, unit, t[max(0, i - 80):i + 120] if i >= 0 else ""))
        hits.sort(key=lambda x: (-x[0], -x[1]))
        self.save()
        return [{"course": c, "unit": u, "match": round(s, 2), "snippet": sn} for _, s, c, u, sn in hits[:limit]]
