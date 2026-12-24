#!/usr/bin/env python3
"""
Duplicates and near-duplicates in the archive, from page fingerprints (tools/pagehash.py), and merging them.

    python3 tools/dupes.py find                 what's duplicated (needs fingerprints: tools/pagehash.py first)
    python3 tools/dupes.py merge --same-course  merge every 'same file' group that sits in one course

Kinds (between two files):
  identical   the same bytes
  same        same pages, page for page (what is drawn, or the text, or the picture): the same document saved again
              by WhatsApp / Classroom / Drive / a phone app, with other metadata. Merged on approval.
  contained   every page of one is inside the other (a paper that is also in a compilation). Shown, both kept.
  similar     most pages shared (≥ 60 % of the smaller). Shown for a person to judge.

Merging a group keeps one file (better scan, proper name, more details, the earlier URL), gives it every credit and
any detail it lacked (year, teacher, author, title), and removes the others from the catalog with a pointer to it,
so old links lead to the kept file. Their local copies move to _Inbox/_Duplicates/ (nothing is deleted; Hugging Face
keeps them too). 'Not duplicates' decisions are kept in catalog/dupes-ignore.json.
"""
import argparse
import json
import math
import os
import re
import shutil
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import pagehash  # noqa: E402
import rules  # noqa: E402
import sej  # noqa: E402
from sorter import pipeline  # noqa: E402

IGNORE = os.path.join(REPO, "catalog", "dupes-ignore.json")
DUP_DIR = os.path.join(REPO, "_Inbox", "_Duplicates")
STOP_DF = 12            # a page key shared by more files than this is boilerplate (blank page, standard cover)
SIMILAR = 0.6
META_FILL = ("year", "professor", "author", "title", "summary", "source", "note", "orig")
COPY_MARK = re.compile(r"(?i)_\d\.[a-z0-9]+$|\(\d+\)|\bcopy\b")


# ── pages ─────────────────────────────────────────────────────────────────
def parse(rec):
    """Pages as (c, t, v, i) with the picture signature v decoded to (value, mask)."""
    out = []
    for x in rec.get("pg") or []:
        c, t, v, i = (x.split("|") + ["", "", "", ""])[:4]
        try:
            vb = pagehash.vbits(v) if v else None
        except Exception:  # noqa: BLE001
            vb = None
        out.append((c, t, vb, i))
    return out


def keys_of(page):
    c, t, _v, i = page
    return [k for k in (("c", c), ("t", t), ("i", i)) if k[1]]


def page_match(a, b):
    if a[0] and a[0] == b[0]:
        return True
    if a[1] and b[1]:
        return a[1] == b[1]                                   # both have text: the text decides
    if a[1] or b[1]:
        return False                                          # one page has text, the other none: not the same page
    if a[3] and a[3] == b[3] and not (a[2] and b[2]):
        return True                                           # the same scanned image(s), page not rendered
    if a[2] and b[2]:                                         # a shared image may be a slide template: the page must look the same
        d = pagehash.vdist(a[2], b[2])
        return d is not None and d <= pagehash.V_SAME
    return False


class Index:
    def __init__(self, state, cache=None):
        self.state = state
        cache = cache if cache is not None else pagehash.load_cache()
        self.paths = defaultdict(list)                       # sha → archive paths
        for p, e in state.items():
            if e.get("h") and not e.get("link"):
                self.paths[e["h"]].append(p)
        self.pages = {h: parse(cache[h]) for h in self.paths if h in cache and cache[h].get("pg")}
        self.n = {h: cache[h].get("n", 0) for h in self.pages}
        df = defaultdict(set)
        for h, pg in self.pages.items():
            for page in pg:
                for k in keys_of(page):
                    df[k].add(h)
        self.stop = {k for k, hs in df.items() if len(hs) > STOP_DF}
        self.inv = {k: hs for k, hs in df.items() if k not in self.stop}

        self.by_n = defaultdict(list)                        # files whose pages are pictures only, by page count
        for h, pg in self.pages.items():
            if pg and all(not p[1] for p in pg) and any(p[2] for p in pg):
                self.by_n[len(pg)].append(h)

    def informative(self, page):
        return any(k not in self.stop for k in keys_of(page)) or bool(page[2] and not page[1])

    def candidates(self, pages, me=None):
        cand = defaultdict(int)
        for page in pages:
            for k in keys_of(page):
                for h in self.inv.get(k, ()):
                    if h != me:
                        cand[h] += 1
        first = next((p[2] for p in pages if p[2] and not p[1]), None)
        if first and all(not p[1] for p in pages):             # scans/photos: same page count, first picture alike
            for h in self.alike(first, len(pages)):
                if h != me and h not in cand:
                    cand[h] += 1
        return cand

    def alike(self, sig, n):
        """The picture-only files of n pages whose first picture is the same as sig (pagehash.vdist, all at once)."""
        hs = self.by_n.get(n) or []
        if not hs:
            return []
        try:
            import numpy as np
            np.bitwise_count
        except (ImportError, AttributeError):                    # no numpy ≥ 2 here: one at a time
            firsts = ((h, next((p[2] for p in self.pages[h] if p[2]), None)) for h in hs)
            ds = ((h, pagehash.vdist(sig, o) if o else None) for h, o in firsts)
            return [h for h, d in ds if d is not None and d <= pagehash.V_SAME]
        if not hasattr(self, "_mat"):
            self._mat = {}
        size = 1024                                              # bytes; a signature is 48 × 64 × 2 bits = 768
        arr = lambda x: np.frombuffer(x.to_bytes(size, "big"), dtype=np.uint64)
        if n not in self._mat:
            firsts = [next((p[2] for p in self.pages[h] if p[2]), (0, 0)) for h in hs]
            self._mat[n] = (np.stack([arr(f[0]) for f in firsts]), np.stack([arr(f[1]) for f in firsts]))
        val, mask = self._mat[n]
        common = mask & arr(sig[1])
        total = np.bitwise_count(common).sum(axis=1)
        diff = np.bitwise_count((val ^ arr(sig[0])) & common).sum(axis=1)
        ok = (total >= pagehash.V_MIN_BITS) & (diff <= pagehash.V_SAME * total)
        return [hs[i] for i in np.nonzero(ok)[0]]

    def compare(self, pa, pb):
        """(kind, matched pages of a, of b, informative pages a, b) or None."""
        ia = [p for p in pa if self.informative(p)]
        ib = [p for p in pb if self.informative(p)]
        if not ia or not ib:
            return None
        used, m = set(), 0                                   # one page pairs with at most one page of the other file
        for p in ia:
            for j, q in enumerate(ib):
                if j not in used and page_match(p, q):
                    used.add(j)
                    m += 1
                    break
        if not m:
            return None
        small = min(len(ia), len(ib))
        if len(pa) == len(pb) and m == len(ia) == len(ib):
            kind = "same"
        elif m == small and len(ia) != len(ib):
            kind = "contained"
        elif m >= 2 and m / small >= SIMILAR:
            kind = "similar"
        else:
            return None
        return kind, m, m, len(ia), len(ib)

    def match_file(self, pages):
        """Archive files resembling a new file's pages: [(kind, sha, ma, mb)], best first."""
        out = []
        for h, _ in sorted(self.candidates(pages).items(), key=lambda x: -x[1])[:40]:
            r = self.compare(pages, self.pages[h])
            if r:
                out.append((r[0], h, r[1], r[2]))
        order = {"same": 0, "contained": 1, "similar": 2}
        return sorted(out, key=lambda x: (order[x[0]], -x[2]))


# ── finding ───────────────────────────────────────────────────────────────
def load_ignore():
    try:
        return {frozenset(x) for x in json.load(open(IGNORE, encoding="utf-8")).get("pairs", [])}
    except (OSError, ValueError):
        return set()


def save_ignore(pairs):
    data = {"about": "File pairs (by sha256) a maintainer marked 'not duplicates'; tools/dupes.py leaves them apart.",
            "pairs": sorted(sorted(p) for p in pairs)}
    with open(IGNORE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")


def ignore_keys(members):
    """The pairs to remember when a group is 'not duplicates': by sha, or by path for identical bytes."""
    out = set()
    for i, a in enumerate(members):
        for b in members[i + 1:]:
            out.add(frozenset((a["p"], b["p"])) if a["h"] == b["h"] else frozenset((a["h"], b["h"])))
    return out


STRICT = os.path.join(REPO, ".sej-cache", "pagehash-strict.json")


def load_strict():
    try:
        return json.load(open(STRICT, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_strict(d):
    os.makedirs(os.path.dirname(STRICT), exist_ok=True)
    with open(STRICT + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    os.replace(STRICT + ".tmp", STRICT)


def strict_equal(ds, cache):
    """All copies (PDFs) equal page for page in drawing, fonts, page boxes and visible annotations."""
    ref = None
    for d in ds:
        if not d["p"].lower().endswith(".pdf"):
            return False
        if d["h"] not in cache:
            cache[d["h"]] = pagehash.strict_pages(os.path.join(REPO, d["p"]))
        s = cache[d["h"]]
        if not s:
            return False
        if ref is None:
            ref = s
        elif s != ref:
            return False
    return True


def course_of(p):
    return rules.course_prefix(p)


PEDIA = re.compile(r"(?i)amu[\s_-]*pedia")


def is_pedia(p, meta):
    """From AMU Pedia: it watermarks its PDFs, so a copy from elsewhere is kept when the two aren't identical."""
    return bool(PEDIA.search(p.rsplit("/", 1)[-1]) or PEDIA.search(meta.get("credit") or "") or PEDIA.search(meta.get("source") or ""))


def exact_pages(pa, pb):
    """Every page draws exactly the same content (same content stream and images), page for page: the same file
    with only its metadata/wrapping changed (WhatsApp, Classroom, Drive, 'save as')."""
    return len(pa) == len(pb) and len(pa) > 0 and all(p[0] and p[0] == q[0] for p, q in zip(pa, pb))


def describe(p, state, ix):
    e = state[p]
    m = e.get("meta") or {}
    pg = ix.pages.get(e.get("h")) or []
    return {"p": p, "s": e.get("s", 0), "t": e.get("t", 0), "h": e.get("h"), "n": ix.n.get(e.get("h"), 0),
            "text_pages": sum(1 for x in pg if x[1]), "credit": m.get("credit", ""), "pedia": is_pedia(p, m),
            **{k: m[k] for k in ("year", "professor", "author", "title") if m.get(k)}}


def section_fit(d):
    """A short file belongs in a unit, a long one in Complete-Notes: prefer the copy whose section fits its length."""
    sec = d["p"].split("/")[-2] if d["p"].count("/") >= 2 else ""
    if sec == "Complete-Notes":
        return d["n"] >= 30
    return not (d["n"] >= 30 and sec.startswith("Unit-"))


GENERIC = re.compile(r"(?i)^(class-notes|notes|lecture-slides|lecture-notes)_unit-\d+(_\d{4}-\d\d)?(_\d)?\.[a-z0-9]+$")


def keeper_score(d):
    name = d["p"].rsplit("/", 1)[-1]
    rich = sum(1 for k in ("year", "professor", "author", "title") if d.get(k))
    # a name that says the topic (Class-Notes_Fundamentals-of-Material-Balances) beats a bare Class-Notes_Unit-2
    # size counts in 10 % steps: a sharper scan wins, a few KB of metadata don't
    size_step = int(math.log(max(d["s"], 1), 1.1))
    return (section_fit(d), not COPY_MARK.search(name), d["text_pages"], rich, size_step, not GENERIC.match(name),
            d["s"], -(d["t"] or 0))


def find(state=None, cache=None, log=print, cap=500):
    state = state or sej.load_state()
    ix = Index(state, cache)
    ignore = load_ignore()
    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    why = {}
    for h, ps in ix.paths.items():                           # the same bytes at several paths
        for p in ps[1:]:
            if frozenset((ps[0], p)) not in ignore:             # identical copies are told apart by path
                parent[root(p)] = root(ps[0])
                why[frozenset((ps[0], p))] = "identical"
    contained, similar = [], []
    seen = set()
    strict = load_strict()
    for h, pa in ix.pages.items():
        for h2, _shared in ix.candidates(pa, me=h).items():
            pair = frozenset((h, h2))
            if pair in seen or h2 not in ix.pages:
                continue
            seen.add(pair)
            if pair in ignore:
                continue
            r = ix.compare(pa, ix.pages[h2])
            if not r:
                continue
            kind, ma, mb, na, nb = r
            a, b = ix.paths[h][0], ix.paths[h2][0]
            if kind == "same":
                parent[root(a)] = root(b)
                why[frozenset((a, b))] = "same"
            elif kind == "contained":
                small, big = (a, b) if na < nb else (b, a)
                if "/Syllabus/" in small and ("/_Curriculum/" in big or re.search(r"(?i)syllab", big.rsplit("/", 1)[-1])):
                    continue                                  # a course's syllabus cut from the syllabus book: by design
                contained.append({"small": describe(small, state, ix), "big": describe(big, state, ix),
                                  "pages": min(na, nb)})
            else:
                da, db = describe(a, state, ix), describe(b, state, ix)
                keep = max((da, db), key=lambda d: (not d["pedia"],) + keeper_score(d))
                similar.append({"a": da, "b": db, "shared": f"{ma}/{na} · {mb}/{nb}", "keep": keep["p"],
                                "ratio": round(max(ma / na, mb / nb), 2)})
    groups = defaultdict(list)
    for p in list(parent):
        groups[root(p)].append(p)
    out = []
    def best_first(ds, kind):
        # AMU Pedia watermarks its PDFs: unless the copies are byte-identical, keep one from elsewhere (credits merge)
        ds.sort(key=lambda d: ((kind == "identical" or not d["pedia"]),) + keeper_score(d), reverse=True)
        return ds

    def emit(ds, kind):
        hs = {d["h"] for d in ds}
        courses = {course_of(d["p"]) for d in ds}
        if len(courses) == len(ds) > 1 and len({frozenset(x.strip() for x in d["credit"].split(",") if x.strip())
                                                for d in ds}) == 1:
            return                                            # one copy per course, credits already shared: settled
        out.append({"id": "g" + kind[0] + sorted(hs)[0][:10] + str(len(ds)), "members": ds, "keep": ds[0]["p"],
                    "kind": kind, "safe": kind in ("identical", "metadata"),
                    "same_course": len(courses) == 1, "credit": merged_credit(ds)})

    for members in groups.values():
        if len(members) < 2:
            continue
        ds = [describe(p, state, ix) for p in members]
        # split by exact sameness: copies equal in every byte, or in everything that can show (drawing, fonts, page
        # boxes, visible annotations), are 'safe'; a marked-up or re-exported version is only 'close' to them
        classes = defaultdict(list)
        one_sha = len({d["h"] for d in ds}) == 1
        for d in ds:
            if one_sha:
                key = ("h", d["h"])
            else:
                if d["p"].lower().endswith(".pdf") and d["h"] not in strict:
                    strict[d["h"]] = pagehash.strict_pages(os.path.join(REPO, d["p"]))
                sg = strict.get(d["h"]) if d["p"].lower().endswith(".pdf") else None
                key = ("s", tuple(sg)) if sg else ("h", d["h"])
            classes[key].append(d)
        reps = []
        for cls in classes.values():
            kind = "identical" if len({x["h"] for x in cls}) == 1 else "metadata"
            best_first(cls, kind)
            if len(cls) >= 2:
                emit(cls, kind)
            reps.append(cls[0])
        if len(reps) >= 2:
            emit(best_first(list(reps), "close"), "close")
    save_strict(strict)
    out.sort(key=lambda g: (not g["same_course"], g["members"][0]["p"]))
    contained.sort(key=lambda x: x["big"]["p"])
    similar.sort(key=lambda x: -x["ratio"])
    stats = {"files": sum(len(v) for v in ix.paths.values()), "fingerprinted": sum(len(ix.paths[h]) for h in ix.pages),
             "groups": len(out), "extra_copies": sum(len(g["members"]) - 1 for g in out),
             "safe_groups": sum(1 for g in out if g["safe"] and g["same_course"])}
    log(f"{stats['fingerprinted']}/{stats['files']} files fingerprinted · {stats['groups']} groups of the same file "
        f"({stats['extra_copies']} extra copies) · {len(contained)} contained · {len(similar)} similar")
    return {"stats": stats, "groups": out, "contained": contained[:cap], "similar": similar[:cap]}


def merged_credit(ds):
    c = ""
    for d in ds:
        c = pipeline.merge_credit(c, d.get("credit"))
    return c


# ── merging ───────────────────────────────────────────────────────────────
def merge_ops(state, keep, others):
    """Catalog operations: the kept file gets every credit and missing details; the others go, pointing to it."""
    km = dict(state[keep].get("meta") or {})
    meta = {}
    credit = km.get("credit", "")
    for p in others:
        om = state[p].get("meta") or {}
        credit = pipeline.merge_credit(credit, om.get("credit"))
        for k in META_FILL:
            if om.get(k) and not km.get(k) and k not in meta:
                meta[k] = om[k]
    if credit and credit != km.get("credit"):
        meta["credit"] = credit
    aka = list(km.get("aka") or [])                          # keep every name: a later sorter may need them
    for p in others:
        for a in [p, *((state[p].get("meta") or {}).get("aka") or [])]:
            if a != keep and a not in aka:
                aka.append(a)
    if aka != list(km.get("aka") or []):
        meta["aka"] = aka
    ops = [{"op": "meta", "p": keep, "meta": meta}] if meta else []
    ops += [{"op": "remove", "p": p, "reason": "duplicate", "of": keep} for p in others]
    return ops


def per_course(paths, state=None):
    """A group spread over several courses: (keep, others) inside each course, and every kept copy gets every
    credit (a course in two programmes keeps its own copy)."""
    state = state or sej.load_state()
    ix_pages = {}
    by = defaultdict(list)
    for p in paths:
        if p in state:
            by[course_of(p)].append(p)
    everyone = ""
    for p in paths:
        if p in state:
            everyone = pipeline.merge_credit(everyone, (state[p].get("meta") or {}).get("credit"))
    out = []
    for ps in by.values():
        ds = sorted(({"p": p, "s": state[p].get("s", 0), "t": state[p].get("t", 0), "n": 0, "text_pages": 0,
                      **{k: v for k, v in (state[p].get("meta") or {}).items() if k in ("year", "professor", "author", "title")}}
                     for p in ps), key=keeper_score, reverse=True)
        out.append((ds[0]["p"], [d["p"] for d in ds[1:]]))
    return out, everyone


def merge(groups, note="", log=print, move_files=True, credit_all=None):
    """groups: [(keep, [others])]. Writes one change set; returns its path (None if nothing to do)."""
    state = sej.load_state()
    ops, moved = [], 0
    for keep, others in groups:
        others = [p for p in others if p in state and p != keep]
        if keep not in state:
            continue
        if others:
            ops += merge_ops(state, keep, others)
        if credit_all:                                         # copies kept in other courses share every credit
            have = next((o["meta"].get("credit") for o in ops if o["op"] == "meta" and o["p"] == keep and "credit" in o["meta"]),
                        (state[keep].get("meta") or {}).get("credit", ""))
            c = pipeline.merge_credit(have, credit_all)
            if c != have:
                m = next((o for o in ops if o["op"] == "meta" and o["p"] == keep), None)
                if m:
                    m["meta"]["credit"] = c
                else:
                    ops.append({"op": "meta", "p": keep, "meta": {"credit": c}})
    if not ops:
        return None
    path = sej.write_change(ops, {"kind": "dedup", "by": "maintainer", "note": note or "duplicates merged"}, "dedup")
    if move_files:
        gone = {op["p"] for op in ops if op["op"] == "remove"}
        kept = {p.lower() for p in sej.load_state() if p not in gone}
        for op in ops:
            if op["op"] == "remove":
                src = os.path.join(REPO, op["p"])
                if op["p"].lower() in kept:     # on a drive blind to capitals this name IS the kept file
                    continue
                if os.path.exists(src):
                    dst = os.path.join(DUP_DIR, op["p"])
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src, dst)
                    moved += 1
    log(f"{sum(1 for o in ops if o['op'] == 'remove')} copies removed, {sum(1 for o in ops if o['op'] == 'meta')} files "
        f"got merged credits → {os.path.relpath(path, REPO)}; {moved} local copies moved to _Inbox/_Duplicates/")
    return path


def gone(state=None):
    """Removed duplicate → the file it was merged into (followed to a file that still exists), for old links."""
    state = state or sej.load_state()
    m = {}
    for f in sorted(os.listdir(sej.CHANGES)) if os.path.isdir(sej.CHANGES) else []:
        if not f.endswith(".json"):
            continue
        try:
            ch = json.load(open(os.path.join(sej.CHANGES, f), encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for op in ch.get("ops", []):
            if op.get("op") == "remove" and op.get("of"):
                m[op["p"]] = op["of"]
            elif op.get("op") == "move":
                for k, v in list(m.items()):
                    if v == op["from"]:
                        m[k] = op["to"]
    out = {}
    for p, to in m.items():
        seen = set()
        while to in m and to not in state and to not in seen:
            seen.add(to)
            to = m[to]
        if p not in state and to in state:
            out[p] = to
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("--json", help="write the full report here")
    m = sub.add_parser("merge")
    m.add_argument("--same-course", action="store_true",
                   help="merge every group inside one course that is identical or differs only in metadata")
    a = ap.parse_args()
    rep = find()
    if a.cmd == "find":
        for g in rep["groups"][:40]:
            print(("  " if g["same_course"] else "  [different courses] ") + f"{g['kind']}: keep {g['keep']}")
            for d in g["members"][1:]:
                print(f"      drop {d['p']}")
        if a.json:
            json.dump(rep, open(a.json, "w"), indent=1)
    elif a.same_course:
        merge([(g["keep"], [d["p"] for d in g["members"][1:]]) for g in rep["groups"] if g["same_course"] and g["safe"]],
              note="duplicates within a course, merged with tools/dupes.py")


if __name__ == "__main__":
    main()
