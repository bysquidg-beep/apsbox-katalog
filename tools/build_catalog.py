#!/usr/bin/env python3
"""
Membuat catalog.json dari folder store/.

Satu aplikasi = satu folder di store/<id-aplikasi>/ berisi:
    info.txt           teks: nama, versi, deskripsi, dll.   (wajib)
    *.apk              berkas APK kecil (<25 MB)            (boleh belum ada -> "Segera")
                       APK besar: pakai GitHub Releases (sampai 2 GB per berkas),
                       beri tag "<id-aplikasi>-v<versi>", contoh: super-balap-v1.0
    icon.png           logo aplikasi (persegi, 512x512)
    banner.jpg         gambar besar 16:9 (1280x720)
    shot_1.jpg ...     tangkapan layar (shot_1, shot_2, shot_3, ...)

Folder yang namanya diawali "_" atau "." diabaikan.

Dijalankan otomatis oleh GitHub Actions (.github/workflows/catalog.yml),
tetapi bisa juga dijalankan manual:  python tools/build_catalog.py
"""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from urllib.parse import quote

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STORE = os.path.join(ROOT, "store")
OUT = os.path.join(ROOT, "catalog.json")

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
SHOT_RE = re.compile(r"^(?:shot|screenshot|layar)[_\- ]?(\d+)\.(?:png|jpe?g|webp)$", re.I)

ALIASES = {
    "nama": "name", "name": "name",
    "jenis": "kind", "kind": "kind", "tipe": "kind", "kategori": "kind",
    "paket": "package", "package": "package", "packagename": "package",
    "versi": "version", "version": "version", "versionname": "version",
    "kode_versi": "code", "versioncode": "code", "kode": "code",
    "tag": "tag", "label": "tag",
    "ringkas": "desc", "singkat": "desc", "desc": "desc", "ringkasan": "desc",
    "pengembang": "developer", "developer": "developer",
    "apk_url": "apk_url", "url_apk": "apk_url",
    "unggulan": "featured", "featured": "featured",
    "urutan": "order", "order": "order",
}


def warn(msg):
    print(f"::warning::{msg}")


def info(msg):
    print(msg)


def repo_slug():
    slug = os.environ.get("GITHUB_REPOSITORY") or os.environ.get("APSBOX_REPO")
    if slug:
        return slug
    try:
        url = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?$", url)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "GANTI_USERNAME/Apsbox-store"


def branch_name():
    b = os.environ.get("APSBOX_BRANCH") or os.environ.get("GITHUB_REF_NAME")
    if b:
        return b
    try:
        b = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if b and b != "HEAD":
            return b
    except Exception:
        pass
    return "main"


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_info(path):
    """Format: 'kunci: nilai' per baris. Setelah 'deskripsi:' semua baris menjadi deskripsi."""
    data, stats, about = {}, [], []
    in_about = False
    with open(path, "r", encoding="utf-8-sig") as f:
        for raw in f.read().splitlines():
            if in_about:
                about.append(raw.rstrip())
                continue
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if ":" not in line:
                warn(f"{path}: baris diabaikan (tidak ada tanda ':'): {line[:60]}")
                continue
            key, val = line.split(":", 1)
            key, val = key.strip().lower(), val.strip()
            if key in ("deskripsi", "about", "tentang"):
                in_about = True
                if val:
                    about.append(val)
                continue
            if key == "info":
                parts = [x.strip() for x in val.split("|")]
                if len(parts) == 2 and parts[0] and parts[1]:
                    stats.append([parts[0], parts[1]])
                else:
                    warn(f"{path}: 'info' harus berbentuk 'Nilai | Label': {val[:60]}")
                continue
            norm = ALIASES.get(key)
            if norm is None:
                warn(f"{path}: kunci tidak dikenal: '{key}'")
                continue
            data[norm] = val
    text = "\n".join(about).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return data, stats, text


def aapt_tools():
    found = []
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or "/usr/local/lib/android/sdk"
    for name in ("aapt2", "aapt"):
        found += sorted(glob.glob(os.path.join(sdk, "build-tools", "*", name)), reverse=True)
        w = shutil.which(name)
        if w:
            found.append(w)
    return found


BADGING_RE = re.compile(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'")


def parse_badging(text):
    m = BADGING_RE.search(text)
    if not m:
        return None
    label = re.search(r"application-label:'([^']*)'", text)
    return {
        "package": m.group(1),
        "code": int(m.group(2)),
        "version": m.group(3),
        "label": label.group(1) if label else "",
    }


def apk_meta(apk_path):
    """Baca nama paket dan versi langsung dari APK (kalau aapt tersedia)."""
    for tool in aapt_tools():
        try:
            out = subprocess.run(
                [tool, "dump", "badging", apk_path],
                capture_output=True, text=True, timeout=120,
            ).stdout
            meta = parse_badging(out)
            if meta:
                return meta
        except Exception:
            continue
    return None


def remote_size(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "ApsBox-catalog"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def api_get(url, token):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ApsBox-catalog"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_releases(slug):
    """Semua Release publik (bukan draft / pra-rilis), terbaru lebih dulu."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    out = []
    try:
        for page in range(1, 11):
            data = api_get(f"https://api.github.com/repos/{slug}/releases?per_page=100&page={page}", token)
            if not data:
                break
            out += [r for r in data if not r.get("draft") and not r.get("prerelease")]
            if len(data) < 100:
                break
    except Exception as e:
        warn(f"Gagal membaca GitHub Releases ({e}). Aplikasi dari Releases dilewati.")
    out.sort(key=lambda r: r.get("published_at") or r.get("created_at") or "", reverse=True)
    return out


def release_for(releases, fid):
    """Release terbaru yang tag-nya '<id>' atau '<id>-v1.2' / '<id>-1.2'. Mengembalikan (release, asset)."""
    pat = re.compile(r"^" + re.escape(fid) + r"(?:-v?\d.*)?$", re.I)
    for rel in releases:
        if not pat.match(rel.get("tag_name", "")):
            continue
        apks = sorted((a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".apk")),
                      key=lambda a: a["name"])
        if apks:
            return rel, apks[-1]
    return None, None


def download_for_inspection(url, dest, limit=2 * 1024 ** 3):
    """Unduh APK sementara untuk membaca nama paket / versi dan menghitung SHA-256."""
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "ApsBox-catalog"})
    total = 0
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise IOError("berkas lebih dari 2 GB")
            f.write(chunk)
            h.update(chunk)
    return h.hexdigest()


def load_previous():
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            return {a["id"]: a for a in json.load(f).get("apps", [])}
    except Exception:
        return {}


def last_commit_time(folder):
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", folder],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        return int(out) if out else 0
    except Exception:
        return 0


def to_int(value, default=0):
    try:
        return int(str(value).strip())
    except Exception:
        return default


def is_yes(value):
    return str(value).strip().lower() in ("ya", "yes", "true", "1", "y")


def main():
    slug, branch = repo_slug(), branch_name()
    base = f"https://raw.githubusercontent.com/{slug}/{branch}"
    info(f"Repositori: {slug} ({branch})")

    if not os.path.isdir(STORE):
        warn("Folder store/ tidak ada. Membuat katalog kosong.")
        folders = []
    else:
        folders = sorted(
            d for d in os.listdir(STORE)
            if os.path.isdir(os.path.join(STORE, d)) and not d.startswith(("_", "."))
        )

    previous = load_previous()
    releases = fetch_releases(slug)
    info(f"GitHub Releases terbaca: {len(releases)}")

    apps = []
    for fid in folders:
        folder = os.path.join(STORE, fid)
        info_path = os.path.join(folder, "info.txt")
        if not os.path.isfile(info_path):
            warn(f"store/{fid}: tidak ada info.txt, folder dilewati.")
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9\-_]*", fid):
            warn(f"store/{fid}: sebaiknya nama folder hanya huruf kecil, angka, tanda minus.")

        data, stats, about = parse_info(info_path)
        files = {n.lower(): n for n in os.listdir(folder)}

        def url_for(filename):
            digest = hashlib.sha1(open(os.path.join(folder, filename), "rb").read()).hexdigest()[:8]
            return f"{base}/{quote('store/' + fid + '/' + filename)}?v={digest}"

        def first_named(stem):
            for ext in IMG_EXT:
                if stem + ext in files:
                    return files[stem + ext]
            return None

        icon_f, banner_f = first_named("icon"), first_named("banner")
        shot_files = []
        for lower, real in files.items():
            m = SHOT_RE.match(real)
            if m:
                shot_files.append((int(m.group(1)), real))
        shot_files.sort()

        apks = sorted(n for n in os.listdir(folder) if n.lower().endswith(".apk"))
        apk_url, apk_size, apk_sha = "", 0, ""
        meta = None
        source = ""
        rel, asset = release_for(releases, fid)
        if data.get("apk_url"):
            apk_url = data["apk_url"].strip()
            apk_size = remote_size(apk_url)
            source = "apk_url"
        elif asset:
            apk_url = asset["browser_download_url"]
            apk_size = int(asset.get("size") or 0)
            apk_sha = str(asset.get("digest") or "").replace("sha256:", "")
            source = f"Release {rel['tag_name']}"
            prev = previous.get(fid, {})
            prev_apk = prev.get("apk") or {}
            if prev_apk.get("url") == apk_url and prev_apk.get("size") == apk_size and prev.get("package"):
                # Berkas yang sama dengan katalog sebelumnya: pakai ulang, tanpa mengunduh lagi.
                meta = {"package": prev.get("package", ""), "code": prev.get("versionCode", 0),
                        "version": prev.get("versionName", "")}
                apk_sha = apk_sha or prev_apk.get("sha256", "")
            elif not (data.get("package") and data.get("code")) or not apk_sha:
                tmp = os.path.join(ROOT, f".tmp_{fid}.apk")
                try:
                    info(f"  ... membaca {asset['name']} dari Release (unduh sementara)")
                    apk_sha = download_for_inspection(apk_url, tmp)
                    meta = apk_meta(tmp)
                except Exception as e:
                    warn(f"store/{fid}: gagal membaca APK dari Release ({e}).")
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
            if not data.get("version") and not (meta or {}).get("version"):
                m = re.search(r"-v?(\d.*)$", rel["tag_name"])
                if m:
                    meta = dict(meta or {}, version=m.group(1))
        elif apks:
            if len(apks) > 1:
                warn(f"store/{fid}: ada {len(apks)} berkas APK, yang dipakai: {apks[-1]}")
            apk_file = apks[-1]
            apk_path = os.path.join(folder, apk_file)
            apk_size = os.path.getsize(apk_path)
            apk_sha = sha256_of(apk_path)
            apk_url = f"{base}/{quote('store/' + fid + '/' + apk_file)}"
            meta = apk_meta(apk_path)
            source = "folder"
            if apk_size > 95 * 1024 * 1024:
                warn(f"store/{fid}/{apk_file} berukuran {apk_size // 1048576} MB. GitHub menolak berkas >100 MB; "
                     f"pindahkan APK ke GitHub Releases (tag '{fid}-v1.0').")

        package = data.get("package") or (meta or {}).get("package", "")
        version = data.get("version") or (meta or {}).get("version", "")
        code = to_int(data.get("code"), (meta or {}).get("code", 0))
        if apk_url and not package:
            warn(f"store/{fid}: nama paket tidak diketahui. Isi 'paket:' di info.txt "
                 f"supaya tombol Buka/Perbarui berfungsi.")
        if apk_url and code <= 0:
            code = 1
            warn(f"store/{fid}: kode versi tidak diketahui, dipakai 1. Isi 'kode_versi:' di info.txt.")

        kind = "Game" if data.get("kind", "").strip().lower() == "game" else "Aplikasi"
        name = data.get("name") or (meta or {}).get("label") or fid.replace("-", " ").title()
        if not about:
            about = data.get("desc", "")
        desc = data.get("desc") or (about.split("\n")[0][:80] if about else "")
        tag = data.get("tag") or kind

        apps.append({
            "id": fid,
            "name": name,
            "kind": kind,
            "tag": tag,
            "desc": desc,
            "about": about,
            "developer": data.get("developer", ""),
            "package": package,
            "versionName": version,
            "versionCode": code,
            "apk": {"url": apk_url, "size": apk_size, "sha256": apk_sha},
            "icon": url_for(icon_f) if icon_f else "",
            "banner": url_for(banner_f) if banner_f else "",
            "shots": [url_for(real) for _, real in shot_files],
            "info": stats[:3],
            "updated": last_commit_time(os.path.relpath(folder, ROOT)),
            "featured": is_yes(data.get("featured", "")),
            "_order": to_int(data.get("order"), 1000),
        })
        state = f"siap diunduh ({source}, {apk_size // 1048576} MB)" if apk_url else "segera (belum ada APK)"
        info(f"  + {name} [{kind}] {state}, {len(shot_files)} tangkapan layar")

    apps.sort(key=lambda a: (a["_order"], a["name"].lower()))
    for a in apps:
        del a["_order"]

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "apps": apps}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    info(f"catalog.json ditulis: {len(apps)} aplikasi.")


if __name__ == "__main__":
    sys.exit(main())
