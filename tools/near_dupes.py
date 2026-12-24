#!/usr/bin/env python3
"""Almost-duplicates inside one course, checked by eye before anything is merged.

    python3 tools/near_dupes.py pairs                 # which pairs to look at (from fingerprints and from file names)
    python3 tools/near_dupes.py check [--budget S]    # the AI looks at both files, twice, the second time swapped (resumable)
    python3 tools/near_dupes.py report                # verdicts: what would merge, what stays for a person
    python3 tools/near_dupes.py merge --write         # merge the sure ones (tools/dupes.py merge: credits joined, old links kept)

Pairs come from three places, always within one course (a course in two programmes keeps its own copy of a file):
  same      fingerprints say every page matches, but the files are not byte- or drawing-identical (another export or scan)
  similar   most pages match (also: one file holds at least 90 % of a slightly longer one)
  paper     two question papers of the same exam type and session whose fingerprints differ: often two students'
            photos of one paper, sometimes two different papers
A pair is 'sure' only when both looks say the same content, nothing on one side is missing from the other, and
neither carries answers or notes the other lacks. Everything else is listed, never merged."""
import argparse, base64, io, json, os, re, sys, threading, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import dupes, sej  # noqa: E402

WORK = os.path.join(REPO, ".sej-cache", "near-dupes")
PAIRS, CHECKS = os.path.join(WORK, "pairs.json"), os.path.join(WORK, "checks.json")
LOCK = threading.Lock()                       # pdfium is not thread-safe
PAPER = re.compile(r"^(Sem-End(?:-Supplementary)?|Mid-Sem|Prof-Exam|Z_Sessional|Z_Terminal|Paper)(?:-\d)?_((?:19|20)\d\d(?:-\d\d)?)", re.I)
ANSWERED = re.compile(r"(?i)solution|solved|answer|handwritten|compilation|collection|unsorted")
KINDS = (".pdf", ".jpg", ".jpeg", ".png")


def load(p, d):
    try:
        return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return d


def save(p, d):
    os.makedirs(WORK, exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=0)
    os.replace(p + ".tmp", p)


def cmd_pairs(a):
    st = sej.load_state()
    ix = dupes.Index(st)
    rep = dupes.find(st, cap=10 ** 6)
    out, seen = [], set()
    ignore = dupes.load_ignore()

    def add(p, q, kind):
        k = tuple(sorted((p, q)))
        hp, hq = st[p]["h"], st[q]["h"]
        if k in seen or hp == hq or frozenset((hp, hq)) in ignore or dupes.course_of(p) != dupes.course_of(q):
            return
        seen.add(k)
        out.append({"a": k[0], "b": k[1], "kind": kind})
    for g in rep["groups"]:
        if g["kind"] == "close":
            for x, y in combinations(g["members"][:8], 2):
                add(x["p"], y["p"], "same")
    for s in rep["similar"]:
        add(s["a"]["p"], s["b"]["p"], "similar")
    for c in rep["contained"]:
        if c["pages"] >= 0.9 * max(c["big"]["n"], 1):
            add(c["small"]["p"], c["big"]["p"], "similar")
    papers = defaultdict(list)
    for p, e in st.items():
        n = os.path.basename(p)
        m = PAPER.match(n)
        if m and not e.get("link") and "/PYQs-and-Assignments/" in p and n.lower().endswith(KINDS) and not ANSWERED.search(n):
            papers[(dupes.course_of(p), m.group(1).lower(), m.group(2))].append(p)
    for ps in papers.values():
        for x, y in combinations(sorted(ps)[:12], 2):
            add(x, y, "paper")
    save(PAIRS, out)
    n = defaultdict(int)
    for x in out:
        n[x["kind"]] += 1
    print(len(out), "pairs to look at:", dict(n))


def pages_of(path):
    if not path.lower().endswith(".pdf"):
        return 1
    import pypdfium2 as pdfium
    with LOCK:
        d = pdfium.PdfDocument(path)
        n = len(d)
        d.close()
    return n


def picture(path, i):
    from PIL import Image, ImageOps
    if path.lower().endswith(".pdf"):
        import pypdfium2 as pdfium
        with LOCK:
            d = pdfium.PdfDocument(path)
            pg = d[i]
            w, h = pg.get_size()
            im = pg.render(scale=1100 / max(min(w, h), 1)).to_pil()
            d.close()
    else:
        im = ImageOps.exif_transpose(Image.open(path))
    im = im.convert("L")
    im.thumbnail((1100, 1500))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=68)
    return base64.b64encode(b.getvalue()).decode()


def which_pages(pair, ix, st):
    """(pages of a, pages of b) to show: all of a short file; of a long one its pages that match nothing on the other
    side, plus the first and last."""
    A, B = (os.path.join(REPO, pair[k]) for k in "ab")
    na, nb = pages_of(A), pages_of(B)
    if na <= 4 and nb <= 4:
        return list(range(na)), list(range(nb)), na, nb, []
    pa, pb = ix.pages.get(st[pair["a"]]["h"]) or [], ix.pages.get(st[pair["b"]]["h"]) or []

    def lone(x, y):
        return [i for i, p in enumerate(x) if ix.informative(p) and not any(dupes.page_match(p, q) for q in y)]
    la, lb = lone(pa, pb), lone(pb, pa)

    def pick(l, n):
        s = sorted(set(l[:4]) | {0, n - 1})
        return [i for i in s if i < n]
    return pick(la, na), pick(lb, nb), na, nb, [len(la), len(lb)]


ASK = ("You are checking whether two files of an exam/notes archive are duplicates. FILE 1 has {na} pages, FILE 2 has {nb} pages; "
       "you see {how}. Compare what is printed or written: course, exam, session, question numbers and wording, figures, handwriting. "
       "Different scans, photos, crops, rotations, stamps, watermarks, print quality and file names do not matter.\nAnswer JSON only: "
       "{{\"same\": true only if both show the same document (for an exam: the very same question paper, not another year, "
       "another set or another exam of that course), \"only_in_1\": true if FILE 1 has real content (a page, questions, worked answers, added notes) that "
       "FILE 2 lacks, \"only_in_2\": the same the other way round, \"clearer\": 1, 2 or 0 when alike, \"readable\": false if either is too "
       "unclear to judge, \"why\": \"max 20 words\"}}")


def look(pair, swap, ix, st):
    from sorter import llm
    ia, ib, na, nb, lone = which_pages(pair, ix, st)
    one, two = (("b", ib, nb), ("a", ia, na)) if swap else (("a", ia, na), ("b", ib, nb))
    content = []
    for k, (side, idx, _n) in enumerate((one, two), 1):
        for i in idx:
            content.append({"type": "text", "text": f"FILE {k}, page {i + 1}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                        "data": picture(os.path.join(REPO, pair[side]), i)}})
    how = "every page" if not lone else ("the first and last page of each and the pages for which page fingerprints found no "
                                         "partner in the other file; every other page is already known to match")
    content.append({"type": "text", "text": ASK.format(na=one[2], nb=two[2], how=how)})
    err = None
    for _ in range(3):
        try:
            r = llm.client()({"max_tokens": 300, "messages": [{"role": "user", "content": content}]})
            j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
            o1, o2, cl = bool(j.get("only_in_1")), bool(j.get("only_in_2")), int(j.get("clearer") or 0)
            if swap:
                o1, o2, cl = o2, o1, {1: 2, 2: 1}.get(cl, 0)
            return {"same": j.get("same") is True and j.get("readable") is not False, "only_a": o1, "only_b": o2, "clearer": cl,
                    "why": str(j.get("why") or "")[:160], "na": na, "nb": nb, "lone": lone}
        except Exception as e:  # noqa: BLE001
            err = e
    return {"error": str(err)[:120]}


def key(p):
    return p["a"] + "|" + p["b"]


def cmd_check(a):
    st = sej.load_state()
    ix = dupes.Index(st)
    pairs = [p for p in load(PAIRS, []) if p["a"] in st and p["b"] in st]
    done = load(CHECKS, {})
    todo = [p for p in pairs if key(p) not in done]
    t0 = time.time()

    def one(p):
        if time.time() - t0 > a.budget:
            return None
        try:
            v1 = look(p, False, ix, st)
            if "error" in v1:
                return p, None
            if not v1["same"]:                               # one 'no' settles it: a second look only confirms a 'yes'
                return p, [v1]
            v2 = look(p, True, ix, st)
            return (p, [v1, v2]) if "error" not in v2 else (p, None)
        except Exception as e:  # noqa: BLE001
            return p, [{"same": False, "why": f"could not be opened: {type(e).__name__}"}]
    n = 0
    with ThreadPoolExecutor(a.jobs) as ex:
        for r in ex.map(one, todo):
            if r and r[1]:
                done[key(r[0])] = r[1]
                n += 1
                if n % 40 == 0:
                    save(CHECKS, done)
    save(CHECKS, done)
    print(f"{n} pairs looked at; {len(todo) - n} to go")


def verdict(vs):
    """'sure-a' / 'sure-b' (which one to keep), or why not."""
    if not vs or not all(v.get("same") for v in vs) or len(vs) < 2:
        return "different" if vs and not vs[0].get("same") else "looks disagree"
    na, nb, lone = vs[0]["na"], vs[0]["nb"], vs[0].get("lone")
    if lone:                                             # long files: only some pages were shown
        if min(na, nb) < 0.9 * max(na, nb):
            return "one is only a part of the other"
        if max(lone) > 4:
            return "too many pages without a partner"
    la, lb = any(v["only_a"] for v in vs), any(v["only_b"] for v in vs)
    if la and lb:
        return "each has something the other lacks"
    if la or lb:                                         # one is the other plus more: sure only when both looks say so
        k = "only_a" if la else "only_b"
        if not all(v[k] for v in vs):
            return "looks disagree"
        return "sure-a" if la else "sure-b"
    if vs[0]["na"] != vs[0]["nb"]:                          # alike in content though not in pages: keep the longer one
        return "sure-a" if vs[0]["na"] > vs[0]["nb"] else "sure-b"
    c = [v["clearer"] for v in vs]
    return "sure-a" if c.count(1) > c.count(2) else "sure-b" if c.count(2) > c.count(1) else "sure-either"


def groups(st):
    """[(keep, [others])] from the sure pairs. In a chain every member must be tied to the kept file itself."""
    done = load(CHECKS, {})
    better, sure = defaultdict(int), defaultdict(set)
    for k, vs in done.items():
        a, b = k.split("|")
        v = verdict(vs)
        if a not in st or b not in st or not v.startswith("sure"):
            continue
        sure[a].add(b)
        sure[b].add(a)
        if v == "sure-a":
            better[a] += 1
            better[b] -= 1
        elif v == "sure-b":
            better[b] += 1
            better[a] -= 1
    score = lambda p: (better[p], not re.search(r"_\d\.[a-z]+$|\(\d+\)", p), -(st[p].get("t") or 0), -len(p))
    out, used = [], set()
    for p in sorted(sure, key=score, reverse=True):
        if p in used:
            continue
        o = [q for q in sure[p] if q not in used]
        if o:
            out.append((p, sorted(o)))
            used.update([p, *o])
    return out


def cmd_report(a):
    st = sej.load_state()
    done = load(CHECKS, {})
    kinds = {key(p): p["kind"] for p in load(PAIRS, [])}
    n = defaultdict(int)
    for k, vs in done.items():
        n[(kinds.get(k, "?"), re.sub(r"^sure-.*", "sure", verdict(vs)))] += 1
    for k, v in sorted(n.items()):
        print(f"{v:5} {k[0]:8} {k[1]}")
    g = groups(st)
    print(len(g), "groups to merge,", sum(len(o) for _, o in g), "copies would go")


def cmd_merge(a):
    g = groups(sej.load_state())
    print(len(g), "groups,", sum(len(o) for _, o in g), "copies")
    if a.write and g:
        dupes.merge(g, note="almost-duplicates inside a course, each pair compared page by page and by eye twice (tools/near_dupes.py)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("pairs")
    s = sp.add_parser("check"); s.add_argument("--budget", type=float, default=140); s.add_argument("--jobs", type=int, default=10)
    sp.add_parser("report")
    s = sp.add_parser("merge"); s.add_argument("--write", action="store_true")
    a = ap.parse_args()
    {"pairs": cmd_pairs, "check": cmd_check, "report": cmd_report, "merge": cmd_merge}[a.cmd](a)


if __name__ == "__main__":
    main()
