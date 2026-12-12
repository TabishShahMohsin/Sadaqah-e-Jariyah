// Cloudflare Pages Function: the visit counter.
//   GET /api/visitors        → {"count": n}   read only; served from Cloudflare's edge cache for 60 s
//   GET /api/visitors?new=1  → {"count": n}   counts one visit (the site asks this once per browser per day)
//
// It counts visits, not page loads, in the sense of Cloudflare's own analytics: the site sends ?new=1 at most once a
// day per browser (remembered in localStorage), so reloads, clicks around the site and pages still cached from older
// versions don't add to it. Bots and crawlers (Googlebot, GoogleOther and GPTBot run the site's JavaScript) never
// count. Ordinary page loads don't write to the database, which keeps the count fast and inside D1's free limits.
//
// Until December 2026 every page load counted, crawlers included (12,894 by 13 Dec). CORRECTION resets the count once,
// on the first request after deploy, to what Cloudflare's analytics show for people: 7,830 visits from India in the
// 30 days of sej.org.in's traffic (12 Nov-12 Dec 2026), plus the 345 the counter showed before that.
//
// The count lives in a D1 database (binding DB on the Pages project): one row in table counter. To correct it, run
// in the D1 console: UPDATE counter SET n = <count> WHERE id = 1;
// Without DB it falls back to the older KV namespace (binding VISITORS), and without either (local preview) shows none.
const CORRECTION = { key: "corrected-2026-12-13", count: 8175 };
const START = 345;   // the count hits.sh showed when it stopped answering (first run of D1 without KV)
const BUMP = "INSERT INTO counter (id, n) VALUES (1, ?1) ON CONFLICT(id) DO UPDATE SET n = n + 1 RETURNING n";
const READ = "SELECT n FROM counter WHERE id = 1";
const BOT = /bot|crawl|spider|slurp|googleother|preview|headless|lighthouse|pagespeed|facebookexternalhit|embedly|curl|wget|python|go-http|okhttp|node-fetch|axios/i;
const TTL = 60;   // seconds a read-only count is served from the edge cache
const cors = { "Access-Control-Allow-Origin": "*" };   // sej.org.in asks pages.dev

async function fromKv(env) {
  return parseInt(await env.VISITORS?.get("count"), 10) || START;
}

async function table(env) {
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS counter (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)").run();
}

// once per database: replace the page-load count by the corrected visit count (a row in meta marks it done)
let corrected = false;
async function correct(env) {
  if (corrected) return;
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)").run();
  await table(env);
  const r = await env.DB.prepare("INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO NOTHING")
    .bind(CORRECTION.key, String(CORRECTION.count)).run();
  if (r.meta && r.meta.changes) {
    await env.DB.prepare("INSERT INTO counter (id, n) VALUES (1, ?1) ON CONFLICT(id) DO UPDATE SET n = ?1")
      .bind(CORRECTION.count).run();
  }
  corrected = true;
}

async function bump(env) {
  try {
    return (await env.DB.prepare(BUMP).bind(START + 1).first()).n;
  } catch (e) {
    if (!/no such table/i.test(String(e && e.message))) throw e;
    await table(env);   // first run: create the table and carry the count over from KV
    return (await env.DB.prepare(BUMP).bind((await fromKv(env)) + 1).first()).n;
  }
}

async function read(env) {
  try {
    const row = await env.DB.prepare(READ).first();
    return row ? row.n : await fromKv(env);
  } catch (e) {
    if (/no such table/i.test(String(e && e.message))) return await fromKv(env);
    throw e;
  }
}

const json = (count, maxAge) => Response.json({ count }, {
  headers: { ...cors, "Cache-Control": maxAge ? `public, max-age=${maxAge}` : "no-store" },
});

export async function onRequestGet({ request, env, waitUntil }) {
  const url = new URL(request.url);
  const counting = url.searchParams.get("new") === "1" && !BOT.test(request.headers.get("User-Agent") || "");
  const cache = caches.default;
  const key = new Request(url.origin + url.pathname, { method: "GET" });   // one cached copy, whatever the query
  try {
    if (env.DB) await correct(env);
    if (counting && env.DB) {
      const n = await bump(env);
      waitUntil(cache.put(key, json(n, TTL)));   // the next readers see the new count at once
      return json(n, 0);
    }
    if (counting && env.VISITORS) {
      const n = (await fromKv(env)) + 1;
      waitUntil(env.VISITORS.put("count", String(n)).catch(() => {}));
      return json(n, 0);
    }
    const hit = await cache.match(key);
    if (hit) return hit;
    if (!env.DB && !env.VISITORS) return Response.json({ count: null }, { headers: cors });
    const res = json(env.DB ? await read(env) : await fromKv(env), TTL);
    waitUntil(cache.put(key, res.clone()));
    return res;
  } catch {
    return Response.json({ count: null }, { status: 502, headers: { ...cors, "Cache-Control": "no-store" } });
  }
}
