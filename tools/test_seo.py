#!/usr/bin/env python3
"""Checks for the address tables (tools/seo_paths.py) and the function that answers from them. Run: python3 tools/test_seo.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import seo_pages  # noqa: E402
import seo_paths as sp  # noqa: E402

ok = 0


def check(cond, what):
    global ok
    if not cond:
        raise SystemExit("FAILED: " + what)
    ok += 1


C = "Faculty-of-Engineering-and-Technology/BTech-and-BE/Computer-Engineering/Sem4/COC2062_DBMS"
OLD = "Faculty-of-Engineering-and-Technology/BTech-and-BE/Computer-Engineering/_Old/COC2060_DBMS-I"
root = tempfile.mkdtemp()
try:
    ch = os.path.join(root, "changes")
    os.makedirs(ch)
    for n, ops in enumerate([
            [{"op": "move", "from": OLD + "/Unit-1/a.pdf", "to": C + "/Unit-1/a.pdf"},
             {"op": "move", "from": OLD + "/PYQs-and-Assignments/p.pdf", "to": C + "/PYQs-and-Assignments/p_COC2060.pdf"}],
            [{"op": "add", "p": C + "/Unit-1/b.pdf"}, {"op": "remove", "p": C + "/Unit-1/c.pdf", "of": C + "/Unit-1/b.pdf"},
             {"op": "remove", "p": C + "/Unit-1/gone.pdf"}],
            [{"op": "move", "from": C + "/Unit-1/a.pdf", "to": C + "/Unit-1/Notes_A.pdf"}]]):
        json.dump({"ops": ops}, open(os.path.join(ch, f"{n}.json"), "w"))
    came = sp.history(ch, [OLD + "/Unit-1/a.pdf", OLD + "/PYQs-and-Assignments/p.pdf", C + "/Unit-1/c.pdf", C + "/Unit-1/gone.pdf"])
    check(came[OLD + "/Unit-1/a.pdf"] == C + "/Unit-1/Notes_A.pdf", "a file moved twice is followed to where it is now")

    name = lambda x: x.rsplit("/", 1)[-1]  # noqa: E731
    f = lambda n: [n, 1, 1, {"professor": "Prof. O'X"}]  # noqa: E731
    tree = {"n": "", "f": [], "d": []}
    node = tree
    for part in C.split("/"):
        node["d"].append({"n": part, "f": [], "d": []})
        node = node["d"][0]
    node["d"] = [{"n": "Unit-1", "f": [f("Notes_A.pdf"), f("b.pdf"), f("photo & <1>.jpg")], "d": []},
                 {"n": "PYQs-and-Assignments", "f": [f("p_COC2060.pdf"), f("Mid-Sem_2023-24_COC2062.pdf")], "d": []}]
    out = os.path.join(root, "dist")
    os.makedirs(out)
    template = open(os.path.join(HERE, "..", "site", "index.html"), encoding="utf-8").read()
    seo_pages.write(out, {"root": tree}, template, "", came)
    shutil.copy(os.path.join(HERE, "..", "site", "index.html"), os.path.join(out, "404.html"))
    T = {}
    for i in range(sp.SHARDS):
        T.update(json.load(open(os.path.join(out, "seo", f"{i}.json"), encoding="utf-8")))
    check(T[OLD]["r"] == C and T[OLD + "/Unit-1"]["r"].startswith(C), "an old course's folder leads to the new course")
    check(T[OLD + "/PYQs-and-Assignments/p.pdf"]["r"].endswith("p_COC2060.pdf"), "a renamed file is found")
    check(T[C + "/Unit-1/c.pdf"]["r"] == C + "/Unit-1/b.pdf", "a merged duplicate leads to the kept file")
    check(C + "/Unit-1/gone.pdf" not in T, "a file taken out for good stays a 404")
    check("question paper" in T[C + "/PYQs-and-Assignments/Mid-Sem_2023-24_COC2062.pdf"]["t"], "papers are named as question papers")
    check(T[C + "/Unit-1/photo & <1>.jpg"]["c"] == C, "a picture counts towards its course")
    home = open(os.path.join(out, "index.html"), encoding="utf-8").read()
    check("B.Tech study material" in home and "Loading index" not in home, "the home page has text and links")

    if shutil.which("node"):  # the function itself, against these tables
        js = os.path.join(root, "t.mjs")
        shutil.copy(os.path.join(HERE, "..", "functions", "_middleware.js"), os.path.join(root, "mw.mjs"))
        open(js, "w", encoding="utf-8").write("""
import { onRequest } from './mw.mjs'; import fs from 'fs';
const D = process.argv[2], shell = fs.readFileSync(D + '/404.html', 'utf8');
const asset = u => { let p = D + decodeURIComponent(new URL(u).pathname); if (p.endsWith('/')) p += 'index.html';
  return fs.existsSync(p) && fs.statSync(p).isFile() ? new Response(fs.readFileSync(p)) : new Response(shell, { status: 404 }); };
const out = [];
for (const a of JSON.parse(process.argv[3])) { const u = 'https://sej.org.in/' + a.split('/').map(encodeURIComponent).join('/');
  const r = await onRequest({ request: new Request(u, { headers: { Accept: 'text/html' } }), env: { ASSETS: { fetch: async x => asset(x) } }, next: async () => asset(u) });
  out.push([r.status, r.headers.get('Location'), await r.text()]); }
console.log(JSON.stringify(out));""")
        ask = [C + "/Unit-1/Notes_A.pdf", OLD + "/Unit-1/a.pdf", OLD + "/", C + "/Unit-1/", "nothing", C + "/Unit-1/photo & <1>.jpg",
               C.split("/", 1)[1] + "/Unit-1/b.pdf", C.split("/", 1)[1] + "/", C + "/Unit-1/gone.pdf"]
        r = json.loads(subprocess.run(["node", js, out, json.dumps(ask)], capture_output=True, text=True, check=True).stdout)
        check(r[0][0] == 200 and "Taught by Prof. O&#39;X" in r[0][2] and 'name="sej-file"' in r[0][2], "a file's address is a page")
        check(r[1][0] == 301 and r[1][1].endswith("/Unit-1/Notes_A.pdf") and r[2][0] == 301 and r[2][1] == "/" + C + "/", "old addresses are sent on")
        check(r[3][0] == 200 and f"https://sej.org.in/{C}/" in r[3][2], "a unit's address shows its course")
        check(r[4][0] == 404 and r[8][0] == 404, "an unknown address is still a 404")
        check(r[5][0] == 200 and "photo & <1>" not in r[5][2], "names are escaped")
        check(r[6][1] == "/" + C + "/Unit-1/b.pdf" and r[7][1] == "/" + C + "/", "the renamed top folder is followed")
finally:
    shutil.rmtree(root, ignore_errors=True)
print(f"{ok} checks passed")
