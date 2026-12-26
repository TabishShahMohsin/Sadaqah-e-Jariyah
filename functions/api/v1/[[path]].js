// Cloudflare Pages Function in front of the static API files (api/v1/index.json lists them; tools/hf_publish.py
// write_api writes them). It serves each file unchanged (with its ETag, so If-None-Match gets a 304) and counts
// the call in the D1 database (binding DB): one row per day, endpoint and client, so API use is counted apart from
// site visits (an app reading files.json is not a visitor).
// GET /api/v1/stats.json returns the last 30 days of those counts, and the count of real use: calls to the data
// files from outside apps (not our own site, test scripts, laptops or bots), last 30 days and since the start.
// GET /api/v1/feeds/{all | faculty/<Faculty> | course/<course path>}.{xml | atom | json}: new uploads as RSS 2.0,
// Atom or JSON Feed 1.1, made here from the small static slices in api/v1/feed-data/ (or updates.json for all).
// An address under /api/ that isn't there gets a JSON 404, not the website's page.
const HEAD = { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache",
               "Access-Control-Expose-Headers": "ETag, Last-Modified, Content-Length" };
const PREFLIGHT = { "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
                    "Access-Control-Allow-Headers": "If-None-Match, If-Modified-Since", "Access-Control-Max-Age": "86400" };
const TABLE = "CREATE TABLE IF NOT EXISTS api_calls (day TEXT NOT NULL, path TEXT NOT NULL, client TEXT NOT NULL, " +
              "n INTEGER NOT NULL, PRIMARY KEY (day, path, client))";
const BUMP = "INSERT INTO api_calls (day, path, client, n) VALUES (?1, ?2, ?3, 1) " +
             "ON CONFLICT(day, path, client) DO UPDATE SET n = n + 1";

// who is calling: the website's host for browser apps, else the program's name (python-requests, curl, …)
function client(req) {
  for (const h of ["Origin", "Referer"]) {
    try { const v = req.headers.get(h); if (v) return new URL(v).host.slice(0, 80); } catch { /* not a URL */ }
  }
  const ua = req.headers.get("User-Agent") || "";
  if (/Mozilla\//.test(ua)) return "browser";
  return (ua.split(/[\s/]/)[0] || "unknown").slice(0, 40);
}

async function run(db, sql, ...args) {
  try { return await db.prepare(sql).bind(...args).run(); }
  catch (e) {
    if (!/no such table/i.test(String(e && e.message))) throw e;
    await db.prepare(TABLE).run();
    return db.prepare(sql).bind(...args).run();
  }
}

// callers that aren't apps using the data: our own site, command-line tests, development copies, bots
const NOT_APP = /^(browser|curl|node|wget|python[\w.-]*|go-http-client|unknown|(www\.|staging\.)?sej\.org\.in|([\w-]+\.)?sadaqah-e-jariyah\.pages\.dev|localhost(:\d+)?|127\.[\d.:]+|10\.[\d.:]+|192\.168\.[\d.:]+|\[::1\](:\d+)?)$/i;
const DATA = new Set(["files.json", "programmes.json", "sources.json", "courses.json", "updates.json", "index.json"]);
const isData = p => DATA.has(p) || /^(files|updates|feeds)\//.test(p);

async function stats(env) {
  if (!env.DB) return Response.json({ error: "not set up" }, { status: 503, headers: HEAD });
  const since = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
  let rows = [];
  try {
    rows = (await env.DB.prepare("SELECT path, client, SUM(n) AS n FROM api_calls WHERE day >= ?1 GROUP BY path, client")
      .bind(since).all()).results || [];
  } catch { /* table not created yet: no calls */ }
  let all = [], first = null;
  try {
    all = (await env.DB.prepare("SELECT path, client, SUM(n) AS n, MIN(day) AS first FROM api_calls GROUP BY path, client").all()).results || [];
    first = all.reduce((m, r) => (!m || r.first < m ? r.first : m), null);
  } catch { /* no table */ }
  const real = r => isData(r.path) && !NOT_APP.test(r.client);
  const sum = xs => xs.reduce((s, r) => s + r.n, 0);
  const apps = { calls30: sum(rows.filter(real)), callsAll: sum(all.filter(real)), since: first,
                 clients: [...new Set(all.filter(real).map(r => r.client))].length,
                 names: [...new Set(all.filter(real).map(r => r.client))].slice(0, 50) };
  const by = (k) => Object.entries(rows.reduce((a, r) => (a[r[k]] = (a[r[k]] || 0) + r.n, a), {}))
    .sort((a, b) => b[1] - a[1]).map(([name, n]) => ({ [k]: name, calls: n }));
  return Response.json({ since, calls: rows.reduce((s, r) => s + r.n, 0), clients: new Set(rows.map(r => r.client)).size,
                         apps, byEndpoint: by("path"), byClient: by("client").slice(0, 20) }, { headers: HEAD });
}

// ── feeds ───────────────────────────────────────────────────────────────────
const FEED = /^feeds\/(all|faculty\/([^/]+)|course\/(.+))\.(xml|atom|json)$/;
const TYPES = { xml: "application/rss+xml; charset=utf-8", atom: "application/atom+xml; charset=utf-8",
                json: "application/feed+json; charset=utf-8" };
const NAME = "Sadaqah-e-Jariyah";
// same slice as feed_shard() in tools/hf_publish.py: a course path's first three folders
const shard = p => { const parts = p.split("/"); return parts.slice(0, Math.max(1, Math.min(3, parts.length - 1))).join("/"); };
const words = s => s.replace(/^Faculty-of-/, "Faculty of ").replace(/[-_]+/g, " ").replace(/\band\b/g, "&");
const enc = p => p.split("/").map(encodeURIComponent).join("/");
const xml = s => String(s ?? "").replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "")
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

function item(g, base) {
  const c = g.course;
  const what = c ? `${c.title}${c.codes?.length ? ` (${c.codes.join(" / ")})` : ""}` : words(g.folder.split("/").pop());
  const where = [g.branch, g.semester ? `Semester ${g.semester}` : g.professional ? `Professional ${g.professional}` : g.group]
    .filter(Boolean).join(" · ");
  const files = g.files.map(f => ({ ...f, url: f.url || (f.link ? null : base + enc(f.path)) }));
  const more = g.n - files.length;
  const html = `<p>${xml(plural(g.n, "new file"))} in <a href="${xml(g.page)}">${xml(what)}</a>${where ? ` · ${xml(where)}` : ""}` +
    `${g.by ? `, shared by ${xml(g.by)}` : ""}.</p><ul>` +
    files.map(f => `<li>${f.url ? `<a href="${xml(f.url)}">${xml(f.name)}</a>` : xml(f.name)}${f.section ? ` <small>(${xml(words(f.section))})</small>` : ""}</li>`).join("") +
    `${more > 0 ? `<li>and ${xml(plural(more, "more file"))}</li>` : ""}</ul>`;
  const text = `${plural(g.n, "new file")} in ${what}${where ? ` · ${where}` : ""}${g.by ? `, shared by ${g.by}` : ""}: ` +
    files.map(f => f.name).join(", ") + (more > 0 ? `, and ${plural(more, "more file")}` : "");
  return { id: g.id, title: `${what}: ${plural(g.n, "new file")}`, url: g.page, date: g.date, html, text,
           tags: [words(g.faculty), g.branch].filter(Boolean), by: g.by };
}

function render(fmt, feed) {
  const { title, home, self, items, updated } = feed;
  if (fmt === "json") {
    return JSON.stringify({ version: "https://jsonfeed.org/version/1.1", title, home_page_url: home, feed_url: self,
      description: feed.about, language: "en", items: items.map(i => ({ id: i.id, url: i.url, title: i.title,
        content_html: i.html, content_text: i.text, date_published: i.date, tags: i.tags,
        ...(i.by ? { authors: [{ name: i.by }] } : {}) })) });
  }
  if (fmt === "atom") {
    return `<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">` +
      `<title>${xml(title)}</title><subtitle>${xml(feed.about)}</subtitle><id>${xml(self)}</id>` +
      `<link rel="self" href="${xml(self)}"/><link rel="alternate" href="${xml(home)}"/><updated>${xml(updated)}</updated>` +
      `<author><name>${NAME}</name></author>` +
      items.map(i => `<entry><title>${xml(i.title)}</title><id>urn:sej:${xml(i.id)}</id><link href="${xml(i.url)}"/>` +
        `<updated>${xml(i.date)}</updated><published>${xml(i.date)}</published>` +
        (i.by ? `<author><name>${xml(i.by)}</name></author>` : "") +
        i.tags.map(t => `<category term="${xml(t)}"/>`).join("") +
        `<content type="html">${xml(i.html)}</content></entry>`).join("") + `</feed>`;
  }
  const rfc = d => new Date(d).toUTCString();
  return `<?xml version="1.0" encoding="utf-8"?>\n<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>` +
    `<title>${xml(title)}</title><link>${xml(home)}</link><description>${xml(feed.about)}</description><language>en</language>` +
    `<atom:link href="${xml(self)}" rel="self" type="application/rss+xml"/><lastBuildDate>${rfc(updated)}</lastBuildDate><ttl>60</ttl>` +
    items.map(i => `<item><title>${xml(i.title)}</title><link>${xml(i.url)}</link><guid isPermaLink="false">${xml(i.id)}</guid>` +
      `<pubDate>${rfc(i.date)}</pubDate>${i.tags.map(t => `<category>${xml(t)}</category>`).join("")}` +
      `<description>${xml(i.html)}</description></item>`).join("") + `</channel></rss>`;
}

function notFound(message, extra = {}) {
  return Response.json({ error: "not_found", message, docs: "https://sej.org.in/data/#api", index: "https://sej.org.in/api/v1/index.json", ...extra },
                       { status: 404, headers: HEAD });
}

async function feed(request, env, m) {
  const [, , faculty, course, fmt] = m;
  const kind = faculty ? "faculty" : course ? "course" : "all";
  let name;
  try { name = decodeURIComponent(faculty || course || ""); } catch { return notFound("That feed address isn't valid."); }
  if (/(^|\/)\.\.?(\/|$)/.test(name)) return notFound("That feed address isn't valid.");
  const src = kind === "all" ? "/api/v1/updates.json" : kind === "faculty" ? `/api/v1/feed-data/faculty/${enc(name)}.json`
    : `/api/v1/feed-data/course/${enc(shard(name))}.json`;
  if (!env.ASSETS) return Response.json({ error: "unavailable" }, { status: 503, headers: HEAD });
  const res = await env.ASSETS.fetch(new URL(src, request.url));
  if (!res.ok) return notFound(kind === "faculty" ? `No faculty called ${name}. Faculties are listed in api/v1/index.json.`
    : `No course at ${name}. Course paths are in api/v1/courses.json.`);
  const data = await res.json();
  const etag = `W/"${(data.generated || "").replace(/\D/g, "")}-${fmt}"`;
  const headers = { ...HEAD, "Content-Type": TYPES[fmt], "Cache-Control": "public, max-age=900", ETag: etag,
                    "Last-Modified": new Date(data.generated || Date.now()).toUTCString() };
  if ((request.headers.get("If-None-Match") || "").split(/\s*,\s*/).includes(etag)) return new Response(null, { status: 304, headers });
  let groups = data.groups || [];
  if (kind === "course") groups = groups.filter(g => { const p = g.course?.path || g.folder; return p === name || p.startsWith(name + "/"); });
  groups = groups.slice(0, 50);
  const site = data.site || new URL(request.url).origin;
  const label = kind === "course" ? (groups[0]?.course?.title || words(name.split("/").pop().replace(/^[A-Z0-9-]+_/, "")))
    : kind === "faculty" ? words(name) : null;
  const body = render(fmt, {
    title: label ? `${NAME}: ${label}` : `${NAME}: new uploads`,
    about: `New notes, past papers and syllabi${label ? ` in ${label}` : ""} on ${NAME}, the free archive for Aligarh Muslim University.`,
    home: kind === "all" ? site + "/" : site + "/" + enc(name) + "/",
    self: site + "/api/v1/" + m[0], updated: groups[0]?.date || data.generated, items: groups.map(g => item(g, data.fileBase || "")),
  });
  return new Response(request.method === "HEAD" ? null : body, { headers });
}

// A data file over Cloudflare's 25 MiB limit is stored in parts (dump_api in tools/hf_publish.py): joined here, byte for
// byte, as they arrive. A part that fails breaks the download off, so no app takes a cut-off file for a whole one.
const SPLIT = /^(files|(files|updates)\/[^/]+)\.json$/;   // what dump_api writes
export async function joined(request, env, waitUntil, path) {
  if (!env.ASSETS || !path.endsWith(".json")) return null;
  const get = name => env.ASSETS.fetch(new URL(`/api/v1/${enc(name)}`, request.url));
  const info = await get(path + ".parts.json");
  if (!info.ok) return null;
  const { parts, bytes, generated } = await info.json();
  if (!parts) return null;   // small enough to be one file
  const etag = `W/"${(generated || "").replace(/\D/g, "")}-${bytes}"`;
  const headers = { ...HEAD, "Content-Type": "application/json", "Cache-Control": "no-cache", ETag: etag };
  if ((request.headers.get("If-None-Match") || "").split(/\s*,\s*/).includes(etag)) return new Response(null, { status: 304, headers });
  if (request.method === "HEAD") return new Response(null, { headers });
  let res = await get(`${path}.1.part`);
  if (!res.ok) return Response.json({ error: "unavailable" }, { status: 503, headers: HEAD });
  const { readable, writable } = new TransformStream();
  waitUntil((async () => {
    try {
      for (let n = 1; ; ) {
        await res.body.pipeTo(writable, { preventClose: true });
        if (++n > parts) break;
        res = await get(`${path}.${n}.part`);
        if (!res.ok) throw new Error(`part ${n} of ${path}: ${res.status}`);
      }
      await writable.close();
    } catch (e) { await writable.abort(e).catch(() => {}); }
  })());
  return new Response(readable, { headers });
}

export async function onRequest({ request, env, next, waitUntil, params }) {
  const path = [].concat(params.path || []).join("/");
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { ...HEAD, ...PREFLIGHT } });
  if (request.method !== "GET" && request.method !== "HEAD") {
    return Response.json({ error: "method_not_allowed", message: "The API is read-only: use GET." },
                         { status: 405, headers: { ...HEAD, Allow: "GET, HEAD, OPTIONS" } });
  }
  if (path === "stats.json") return stats(env);
  const count = () => {
    if (env.DB && request.method === "GET") {
      const day = new Date().toISOString().slice(0, 10);
      waitUntil(run(env.DB, BUMP, day, path.startsWith("feeds/") ? path.split("/").slice(0, 2).join("/") : path, client(request)).catch(() => {}));
    }
  };
  const m = path.match(FEED);
  if (m) {
    const out = await feed(request, env, m);
    if (out.status < 400) count();
    return out;
  }
  if (path.startsWith("feed-data/")) return next();  // the feeds' own data: served, not counted
  // Asked first, not after a 404: Cloudflare goes on serving a file's last copy for days after a deploy without it, so
  // a list that has just been split would be answered with its old self.
  if (SPLIT.test(path)) {
    const whole = await joined(request, env, waitUntil, path);
    if (whole) {
      if (whole.ok) count();
      return whole;
    }
  }
  const res = await next();
  if (res.status === 404) return notFound(`Nothing at /api/v1/${path}.`);
  const out = new Response(res.body, res);
  for (const [k, v] of Object.entries(HEAD)) out.headers.set(k, v);
  if (res.ok) count();
  return out;
}
