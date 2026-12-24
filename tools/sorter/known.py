"""Originals the sorter has already filed: the same upload arriving again (a second copy of a folder, another student's
share of the same slides) is credited to the archive's file straight away, before anything is converted or read.

An original that was converted (pptx, docx, photo) has other bytes than the PDF in the archive, so the archive's own
sha256 can't recognise it; the plans of earlier uploads can (.sej-cache/sort/*/plan.json: orig_sha -> where it went)."""
import glob
import json
import os
import re

from . import util

FILED = ("place", "credit", "duplicate")


def index(repo, state):
    """{sha256 of an original: archive path today}, kept in .sej-cache/known-originals.json per plan and its date."""
    cache_path = os.path.join(repo, ".sej-cache", "known-originals.json")
    try:
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    changed = False
    for p in glob.glob(os.path.join(repo, ".sej-cache", "sort", "*", "plan.json")):
        slug, stamp = os.path.basename(os.path.dirname(p)), str(int(os.path.getmtime(p)))
        if (cache.get(slug) or {}).get("t") == stamp:
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                items = json.load(fh)["items"]
        except (OSError, ValueError, KeyError):
            continue
        rows = {}
        for it in items:
            o = it.get("outcome") or {}
            if o.get("action") in FILED and it.get("orig_sha"):
                rows[it["orig_sha"]] = o.get("path") or o.get("target")
        cache[slug], changed = {"t": stamp, "rows": rows}, True
    if changed:
        tmp = f"{cache_path}.{os.getpid()}.tmp"      # several batches may be prepared side by side
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
        os.replace(tmp, cache_path)
    moved, was = history(repo)
    out = {}
    for rows in [c["rows"] for c in cache.values()] + [was]:
        for h, p in rows.items():
            for _ in range(20):
                if not p or p in state or p not in moved:
                    break
                p = moved[p]
            if p in state:
                out.setdefault(h, p)
    return out


def history(repo):
    """From the change log: {old path: new path} (moves, duplicates merged, files converted) and {sha256: path} of
    every file the archive ever held, so the .pptx a .pdf was made from is recognised too."""
    moved, was = {}, {}
    with open(os.path.join(repo, "catalog", "base.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            was[r["h"]] = r["p"]
    for f in sorted(glob.glob(os.path.join(repo, "catalog", "changes", "*.json"))):
        with open(f, encoding="utf-8") as fh:
            ops = json.load(fh).get("ops", [])
        for o in ops:
            if o["op"] == "move":
                moved[o["from"]] = o["to"]
            elif o["op"] == "add" and o.get("h"):
                was[o["h"]] = o["p"]
            elif o["op"] == "remove":
                to = o.get("of") or (re.sub(r"^converted to ", "", o["why"]) if (o.get("why") or "").startswith("converted to ") else None)
                if to:
                    moved[o["p"]] = to
    return moved, was


def settle(items, repo, state, log=print):
    ix = index(repo, state)
    n = 0
    for it in items:
        if it.get("outcome") or it.get("prep_known") or not it.get("path"):
            continue
        it["prep_known"] = True
        it["orig_sha"] = it.get("orig_sha") or util.sha256(it["path"])
        hit = ix.get(it["orig_sha"])
        if hit:
            it["outcome"] = {"action": "credit", "target": hit, "auto": True,
                             "reason": "this very file was sorted before; the archive has it"}
            n += 1
    if n:
        log(f"  {n} files were sorted before: credited to the archive's copies")
