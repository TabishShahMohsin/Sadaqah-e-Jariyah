"""
Addresses for search engines and old links: what the site answers for every address that isn't a page of its own.

A page folder has a real index.html (seo_pages.py). A file's address, a unit's address inside a course, and any address
that has moved do not, and Cloudflare Pages allows only 20,000 files. So they are kept in small tables,
_dist/seo/<0…255>.json, and functions/_middleware.js looks an address up there before it says "404":

  a file        → 200, a page of its own: title, description, where it belongs, the link to the file
  a unit/section → 200, its course's page (whose canonical address is the course)
  a moved address → 301 to where it is now, worked out from the catalog, so every future move is covered as well

A table is {address: entry}; which table an address is in comes from shard(), the same sum in both languages.
"""
import json
import os
import re
from collections import Counter

SHARDS = 256
# top folders renamed as a whole: too many addresses to list, so both sides know the rule (site/app.js MOVED)
PREFIXES = [("BTech-and-BE/", "Faculty-of-Engineering-and-Technology/BTech-and-BE/")]


def shard(path):
    """FNV-1a (32 bit) over the UTF-8 bytes, as in functions/_middleware.js."""
    h = 0x811C9DC5
    for b in path.encode("utf-8"):
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h % SHARDS


def by_rule(p):
    for a, b in PREFIXES:
        if (p + "/").startswith(a):
            return (b + (p + "/")[len(a):]).rstrip("/")
    return p


def history(changes_dir, base):
    """Every address a file ever had → its address now (None if it was taken out and nothing took its place)."""
    now, came = {}, {}   # path → the original addresses that lead there; address → where its file is now

    def put(p):
        now.setdefault(p, set()).add(p)
        came[p] = p

    def send(a, b):
        for x in now.pop(a, {a}):
            came[x] = b
            if b:
                now.setdefault(b, set()).add(x)
    for p in base:
        put(p)
    for f in sorted(os.listdir(changes_dir)) if os.path.isdir(changes_dir) else []:
        if not f.endswith(".json"):
            continue
        with open(os.path.join(changes_dir, f), encoding="utf-8") as fh:
            ops = json.load(fh).get("ops", [])
        for o in ops:
            if o["op"] in ("add", "link"):
                put(o["p"])
            elif o["op"] == "move":
                send(o["from"], o["to"])
                now.setdefault(o["to"], set()).add(o["to"])
                came[o["to"]] = o["to"]
            elif o["op"] == "remove":
                to = o.get("of")
                if not to:  # a deck replaced by its PDF: "converted to <path>"
                    m = re.match(r"(?:converted to|same as) (.+)$", o.get("why") or "")
                    to = m.group(1) if m else None
                send(o["p"], to if to != o["p"] else None)
    return came


def redirects(came, files, folders, is_course, extra=None):
    """Old address → where it is now, for files and for the folders they were in.
    files / folders: the addresses that exist now. extra: known folder moves (programmes.json "moved")."""
    out, votes = {}, {}
    live = files | folders

    def settle(to):
        seen = set()
        while to and to not in live and to not in seen:
            seen.add(to)
            to = came.get(to)
        return to if to in live else None

    def course_of(path):
        parts = path.split("/")
        for i in range(1, len(parts)):
            if is_course(parts[i - 1]):
                return "/".join(parts[:i])
        return None
    for old, new in came.items():
        new = settle(new)
        if old not in live and new and new != by_rule(old):
            out[old] = new
        if not new or new == old:
            continue
        parts, oc, nc = old.split("/"), course_of(old), course_of(new)
        for i in range(1, len(parts)):
            f, rest = "/".join(parts[:i]), "/" + "/".join(parts[i:])
            if f in folders:
                continue
            if new.endswith(rest):                      # the whole folder moved, contents as they were
                votes.setdefault(f, Counter())[new[:-len(rest)]] += 1
            elif oc and nc and len(f) >= len(oc):       # a course merged into another: its new course
                votes.setdefault(f, Counter())[nc] += 1
    for f, c in votes.items():
        to = next((t for t, _ in sorted(c.items(), key=lambda x: (-x[1], x[0])) if t in folders), None)
        if to and to != by_rule(f):
            out[f] = to
    for a, b in (extra or {}).items():
        if a not in folders and b in folders:
            out[a] = b
    # every address inside a moved course that has no better answer goes to the course (its unit folders, mostly)
    return {a: b for a, b in out.items() if a not in live and a != b}


def write(out_dir, table):
    """table: address → entry. Tables left from an earlier build are overwritten, all 256 are always written."""
    folder = os.path.join(out_dir, "seo")
    os.makedirs(folder, exist_ok=True)
    parts = [{} for _ in range(SHARDS)]
    for p in sorted(table):
        parts[shard(p)][p] = table[p]
    for i, t in enumerate(parts):
        with open(os.path.join(folder, f"{i}.json"), "w", encoding="utf-8") as fh:
            json.dump(t, fh, ensure_ascii=False, separators=(",", ":"))
    return max(os.path.getsize(os.path.join(folder, f"{i}.json")) for i in range(SHARDS))
