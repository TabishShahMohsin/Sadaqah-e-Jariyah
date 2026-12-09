#!/usr/bin/env python3
"""
Download a public Google Drive link (file, folder, Doc/Slides/Sheet) into a folder, keeping the folder structure.

    python3 tools/drive_fetch.py <link> <dest-folder>

With DRIVE_API_KEY set it uses the official Drive API. Without it, folders are read from Drive's public embed view
(drive.google.com/embeddedfolderview) and files come from drive.usercontent.google.com; both only see links shared
as 'Anyone with the link'. Used by tools/admin.py for contributions that arrive as Drive links.
"""
import os
import re
import sys
import urllib.parse

import requests

MAX_FILES = 3000
MAX_BYTES = 500 * 1024 * 1024
MAX_DEPTH = 8
API = "https://www.googleapis.com/drive/v3/files"
UA = {"User-Agent": "Mozilla/5.0 (sej-drive-fetch)"}
EXPORT_PATH = {"document": ("pdf", "https://docs.google.com/document/d/{}/export?format=pdf"),
               "presentation": ("pdf", "https://docs.google.com/presentation/d/{}/export/pdf"),
               "spreadsheets": ("xlsx", "https://docs.google.com/spreadsheets/d/{}/export?format=xlsx")}
API_EXPORTS = {"application/vnd.google-apps.document": ("application/pdf", "pdf"),
               "application/vnd.google-apps.presentation": ("application/pdf", "pdf"),
               "application/vnd.google-apps.spreadsheet": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx")}
FOLDER_MIME = "application/vnd.google-apps.folder"


def drive_id(url):
    for pat in (r"/folders/([A-Za-z0-9_-]{10,})", r"/file/d/([A-Za-z0-9_-]{10,})", r"/d/([A-Za-z0-9_-]{10,})", r"[?&]id=([A-Za-z0-9_-]{10,})"):
        m = re.search(pat, url or "")
        if m:
            return m.group(1)
    return None


def kind_of(url):
    """'folder', 'document' / 'presentation' / 'spreadsheets' (Google files), or 'file'."""
    if "/folders/" in url or "embeddedfolderview" in url:
        return "folder"
    m = re.search(r"docs\.google\.com/(document|presentation|spreadsheets)/", url)
    return m.group(1) if m else "file"


def safe(name):
    name = re.sub(r'[\x00-\x1f<>:"|?*\\/]', "_", name or "").strip(" .")
    return name[:150] or "file"


def parse_embed(html):
    """Entries of Drive's embedded folder view: [(id, title, url)]."""
    out = []
    for m in re.finditer(r'<div class="flip-entry" id="entry-([A-Za-z0-9_-]+)".*?<a href="([^"]+)".*?'
                         r'<div class="flip-entry-title">(.*?)</div>', html, re.S):
        import html as _h
        out.append((m.group(1), _h.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip(), _h.unescape(m.group(2))))
    return out


def filename_from(resp, fallback):
    cd = resp.headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd)
    if m:
        return urllib.parse.unquote(m.group(1))
    m = re.search(r'filename="([^"]+)"', cd)
    return m.group(1) if m else fallback


class Fetcher:
    def __init__(self, dest, key=None, log=print):
        self.dest, self.key, self.log = dest, key if key is not None else os.environ.get("DRIVE_API_KEY"), log
        self.files, self.problems, self.bytes = [], [], 0
        self.s = requests.Session()
        self.s.headers.update(UA)

    # ── saving ─────────────────────────────────────────────────────────
    def _target(self, folder, name):
        rel = os.path.join(*[safe(p) for p in folder.split("/") if p], safe(name)) if folder else safe(name)
        path, n = os.path.join(self.dest, rel), 2
        stem, ext = os.path.splitext(path)
        taken = {f[1] for f in self.files}
        while path in taken:                 # two Drive files with one name in one folder
            path = f"{stem}_{n}{ext}"
            n += 1
        return path, os.path.exists(path) and os.path.getsize(path) > 0   # already downloaded by an earlier run

    def _stream(self, url, folder, name_hint, params=None):
        if len(self.files) >= MAX_FILES:
            return
        with self.s.get(url, params=params, stream=True, timeout=60) as r:
            if r.status_code in (401, 403, 404):
                raise ValueError("not shared publicly ('Anyone with the link'), or Google refused the download")
            r.raise_for_status()
            if "text/html" in (r.headers.get("Content-Type") or ""):
                raise ValueError("Google answered with a web page instead of the file (not public, or its download limit was hit)")
            name = filename_from(r, name_hint)
            path, have = self._target(folder, name)
            if have:
                self.files.append((os.path.relpath(path, self.dest), path))
                return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            total = 0
            with open(path + ".part", "wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ValueError("larger than 500 MB")
                    fh.write(chunk)
            os.replace(path + ".part", path)
        self.bytes += total
        self.files.append((os.path.relpath(path, self.dest), path))
        self.log(f"  {os.path.relpath(path, self.dest)}  ({total / 1e6:.1f} MB)")

    def _one(self, fid, kind, folder, name):
        try:
            if kind in EXPORT_PATH:
                ext, url = EXPORT_PATH[kind]
                self._stream(url.format(fid), folder, f"{name or fid}.{ext}")
            else:
                self._stream("https://drive.usercontent.google.com/download", folder, name or fid,
                             {"id": fid, "export": "download", "confirm": "t"})
        except Exception as e:  # noqa: BLE001 — one bad file shouldn't stop the folder
            self.problems.append(f"{folder + '/' if folder else ''}{name or fid}: {e}")

    # ── without a key ──────────────────────────────────────────────────
    def _folder(self, fid, folder, depth):
        r = self.s.get("https://drive.google.com/embeddedfolderview", params={"id": fid}, timeout=30)
        if r.status_code != 200 or "flip-entries" not in r.text:
            self.problems.append(f"couldn't open the Drive folder {folder or fid} (is it shared with 'Anyone with the link'?)")
            return
        for eid, title, url in parse_embed(r.text):
            if len(self.files) >= MAX_FILES:
                self.problems.append(f"more than {MAX_FILES} files; the rest were skipped")
                return
            k = kind_of(url)
            if k == "folder":
                if depth < MAX_DEPTH:
                    self._folder(eid, f"{folder}/{title}" if folder else title, depth + 1)
            else:
                self._one(eid, k, folder, title)

    # ── with a key (official API) ──────────────────────────────────────
    def _api_folder(self, fid, folder, depth):
        token = None
        while True:
            p = {"q": f"'{fid}' in parents and trashed=false", "fields": "nextPageToken,files(id,name,mimeType,size)",
                 "pageSize": 200, "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "key": self.key}
            if token:
                p["pageToken"] = token
            r = self.s.get(API, params=p, timeout=30)
            r.raise_for_status()
            d = r.json()
            for f in d.get("files", []):
                if f["mimeType"] == FOLDER_MIME:
                    if depth < MAX_DEPTH:
                        self._api_folder(f["id"], f"{folder}/{f['name']}" if folder else f["name"], depth + 1)
                else:
                    self._api_file(f, folder)
            token = d.get("nextPageToken")
            if not token:
                return

    def _api_file(self, f, folder):
        try:
            if f["mimeType"] in API_EXPORTS:
                mime, ext = API_EXPORTS[f["mimeType"]]
                self._stream(f"{API}/{f['id']}/export", folder, f"{f['name']}.{ext}", {"mimeType": mime, "key": self.key})
            elif f["mimeType"].startswith("application/vnd.google-apps"):
                self.problems.append(f"{f['name']}: this kind of Google file can't be downloaded")
            else:
                self._stream(f"{API}/{f['id']}", folder, f["name"], {"alt": "media", "supportsAllDrives": "true", "key": self.key})
        except Exception as e:  # noqa: BLE001
            self.problems.append(f"{f.get('name')}: {e}")

    def fetch(self, link):
        fid = drive_id(link)
        if not fid:
            self.problems.append(f"not a Drive link: {link}")
            return self
        k = kind_of(link)
        if self.key:
            r = self.s.get(f"{API}/{fid}", params={"fields": "id,name,mimeType,size", "supportsAllDrives": "true", "key": self.key}, timeout=30)
            if r.status_code in (403, 404):
                self.problems.append(f"{link} isn't shared publicly ('Anyone with the link')")
                return self
            r.raise_for_status()
            meta = r.json()
            if meta["mimeType"] == FOLDER_MIME:
                self._api_folder(fid, "", 0)
            else:
                self._api_file(meta, "")
        elif k == "folder":
            self._folder(fid, "", 0)
        else:
            self._one(fid, k, "", "")
        return self


def fetch(link, dest, log=print, key=None):
    """Download link into dest. Returns (list of (relative, absolute) paths, problems)."""
    os.makedirs(dest, exist_ok=True)
    f = Fetcher(dest, key, log).fetch(link)
    return f.files, f.problems


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    files, problems = fetch(sys.argv[1], sys.argv[2])
    print(f"{len(files)} files")
    for p in problems:
        print("  problem:", p)
