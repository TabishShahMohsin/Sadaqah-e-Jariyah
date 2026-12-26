// Cloudflare Pages Function in front of every page: the site's address is sej.org.in.
// A browser or search engine that opens a page on sadaqah-e-jariyah.pages.dev is sent there with a permanent
// redirect (same path and query). Everything else on pages.dev keeps working, because sej.org.in itself loads its
// code, data and API from pages.dev (served from India; see FAST in site/app.js): only page requests are redirected.
// Preview deployments (<id>.sadaqah-e-jariyah.pages.dev) are left alone, so a deploy can be checked before it is live.
// _routes.json (written by tools/hf_publish.py) keeps the static assets from running this at all.
//
// An address with no page of its own is looked up in the tables of tools/seo_paths.py before it stays a 404: a file
// gets a page with its own title and text (the app opens its preview on top), a unit inside a course gets the course's
// page, and an address that has moved is sent on for good. Any trouble here leaves the plain 404 page, which still works.
const HOME = "https://sej.org.in";
const SHARDS = 256;
// as PREFIXES in tools/seo_paths.py
const PREFIXES = [["BTech-and-BE/", "Faculty-of-Engineering-and-Technology/BTech-and-BE/"]];

const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const enc = p => p.split("/").map(encodeURIComponent).join("/");

// FNV-1a over the UTF-8 bytes, as shard() in tools/seo_paths.py
export function shard(path) {
  let h = 0x811c9dc5;
  for (const b of new TextEncoder().encode(path)) h = Math.imul(h ^ b, 0x01000193) >>> 0;
  return h % SHARDS;
}

async function entry(env, origin, path) {
  const r = await env.ASSETS.fetch(new URL(`/seo/${shard(path)}.json`, origin));
  if (!r.ok) return null;
  const t = await r.json();
  return Object.hasOwn(t, path) ? t[path] : null;
}

function filePage(shell, path, e) {
  const address = `${HOME}/${enc(path)}`, canonical = e.c ? `${HOME}/${enc(e.c)}/` : address;
  const crumbs = e.b.map(([t, p]) => `<span class="sep">›</span><a href="/${enc(p)}/">${esc(t)}</a>`).join("");
  const ld = { "@context": "https://schema.org", "@type": "BreadcrumbList", itemListElement:
    [["Home", ""], ...e.b.map(([t, p]) => [t, enc(p) + "/"]), [e.h, enc(path)]].map(([name, p], i) => ({ "@type": "ListItem", position: i + 1, name, item: `${HOME}/${p}` })) };
  const [parent, up] = e.b[e.b.length - 1] || ["the archive", ""];
  const main = `<header class="page-head"><div class="eyebrow">${esc(e.b.slice(-2).map(x => x[0]).join(" · "))}</div>
<h1 class="file-h1">${esc(e.h)}</h1><p class="lede-sm">${esc(e.d)}</p>
<p class="lede-sm">More notes, PYQs and syllabus: <a href="/${up ? enc(up) + "/" : ""}">${esc(parent)}</a></p></header>`;
  const put = (re, to) => { shell = shell.replace(re, () => to); };
  put(/<title>[\s\S]*?<\/title>/, `<title>${esc(e.t)}</title>`);
  put(/<meta name="description" content="[^"]*">/, `<meta name="description" content="${esc(e.d)}">`);
  put(/<link rel="canonical" href="[^"]*">/, `<link rel="canonical" href="${esc(canonical)}">`);
  put(/<meta property="og:title" content="[^"]*">/, `<meta property="og:title" content="${esc(e.t)}">`);
  put(/<meta property="og:description" content="[^"]*">/, `<meta property="og:description" content="${esc(e.d)}">`);
  put(/<meta property="og:url" content="[^"]*">/, `<meta property="og:url" content="${esc(address)}">`);
  put("</head>", `<meta name="sej-file" content="1">\n<script type="application/ld+json">${JSON.stringify(ld).replace(/</g, "\\u003c")}</script>\n</head>`);
  put('<nav id="crumbs" aria-label="Breadcrumb"></nav>', `<nav id="crumbs" aria-label="Breadcrumb">${crumbs}</nav>`);
  put(/<main id="view">[\s\S]*?<\/main>/, `<main id="view">\n${main}\n</main>`);
  return shell;
}

async function known(env, url, notFound) {
  let path;
  try { path = decodeURIComponent(url.pathname).replace(/^\/+|\/+$/g, ""); } catch { return null; }
  if (!path) return null;
  const go = to => new Response(null, { status: 301, headers: {
    Location: `/${enc(to.p)}${to.file ? "" : "/"}${url.search}`, "Cache-Control": "public, max-age=3600" } });
  const isFile = e => !!(e && e.t);
  const at = async p => { const e = await entry(env, url.origin, p); return e && e.r ? { p: e.r, file: isFile(await entry(env, url.origin, e.r)) } : e && { p, file: isFile(e), e }; };

  const hit = await at(path);
  if (hit && !hit.e) return go(hit);
  if (hit) {
    // one address each: files without a slash at the end
    if (hit.file && url.pathname.endsWith("/")) return go(hit);
    const headers = new Headers(notFound.headers);
    headers.set("Content-Type", "text/html; charset=utf-8");
    headers.set("Cache-Control", "public, max-age=0, must-revalidate");
    for (const h of ["Content-Length", "Content-Encoding", "ETag"]) headers.delete(h);
    if (hit.file) return new Response(filePage(await notFound.clone().text(), path, hit.e), { status: 200, headers });
    const page = await env.ASSETS.fetch(new URL(`/${enc(hit.e.p)}/`, url.origin));
    return page.ok ? new Response(page.body, { status: 200, headers }) : null;
  }
  for (const [a, b] of PREFIXES) {
    if (!(path + "/").startsWith(a)) continue;
    const p = (b + (path + "/").slice(a.length)).replace(/\/$/, "");
    const to = await at(p);
    if (to) return go(to);
    if ((await env.ASSETS.fetch(new URL(`/${enc(p)}/`, url.origin))).ok) return go({ p });
  }
  return null;
}

export async function onRequest({ request, env, next }) {
  const url = new URL(request.url);
  const read = request.method === "GET" || request.method === "HEAD";
  const page = read && !url.pathname.startsWith("/api/") && (request.headers.get("Accept") || "").includes("text/html");
  if (url.hostname === "sadaqah-e-jariyah.pages.dev" && page) {
    return Response.redirect(HOME + url.pathname + url.search, 301);
  }
  const res = await next();
  if (res.status !== 404 || !read || !env.ASSETS || url.pathname.startsWith("/api/")) return res;
  try {
    return (await known(env, url, res)) || res;
  } catch (e) {
    console.log("address lookup failed", url.pathname, e && e.message);
    return res;
  }
}
