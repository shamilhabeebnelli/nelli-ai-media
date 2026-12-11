"""Nelli AI media service: URL -> Telegram file up to ~1.95 GiB over MTProto (Py-Gram).

Two paths, VJ-style where a disk is needed:
  stream: direct URL with Content-Length, bytes go from the download straight into the upload, no disk.
  disk:   yt-dlp or unknown length, per-user folder, download, upload, delete.
"""
import asyncio, base64, ipaddress, json, os, re, shutil, socket, tempfile, time, hmac
from urllib.parse import urlparse, urljoin
import aiohttp
from aiohttp import web
from pygram import Client
from pygram.media import MAX_UPLOAD
from pdfops import OPS, PdfError, ocr_text, run_op as run_pdf_op
from pygram.raw import types as rtypes


def peer(chat_id):
    """Bots may message a user who started the bot with access_hash 0."""
    return rtypes.InputPeerUser(user_id=chat_id, access_hash=0) if isinstance(chat_id, int) and chat_id > 0 else chat_id


SECRET = os.environ.get("MEDIA_SECRET", "")
BUILD = "2026-12-11-pygram"
API_ID = int(os.environ.get("TG_API_ID", "0"))
API_HASH = os.environ.get("TG_API_HASH", "")
BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
WORKDIR = os.environ.get("JOB_DIR", "/tmp/jobs")
LIMIT = int(os.environ.get("MAX_BYTES", str(MAX_UPLOAD)))
YTDLP_HOSTS = re.compile(r"(youtube\.com|youtu\.be|vimeo\.com|instagram\.com|tiktok\.com|twitter\.com|x\.com|facebook\.com|reddit\.com|soundcloud\.com|dailymotion\.com)", re.I)
BLOCK_MARKS = ("sign in to confirm", "not a bot", "http error 403", "please sign in", "confirm you")
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".avi"}

# Optional: a cached yt-dlp YouTube login (OAuth device flow), base64 of the cache file,
# supplied through the environment so it never lands in the image or the repo.
OAUTH_B64 = os.environ.get("YTDLP_OAUTH_B64", "")
OAUTH_FILE = os.environ.get("YTDLP_OAUTH_FILE", "youtube-oauth.json")
CACHE_DIR = os.environ.get("XDG_CACHE_HOME", "/tmp/ytcache")


def setup_oauth():
    """Write the cached YouTube login into the cache dir so yt-dlp can use it."""
    if not OAUTH_B64:
        return False
    try:
        import base64
        os.makedirs(os.path.join(CACHE_DIR, "yt-dlp"), exist_ok=True)
        path = os.path.join(CACHE_DIR, "yt-dlp", OAUTH_FILE)
        with open(path, "wb") as f:
            f.write(base64.b64decode(OAUTH_B64))
        os.chmod(path, 0o600)
        os.environ["XDG_CACHE_HOME"] = CACHE_DIR
        return True
    except Exception:
        return False

OAUTH_READY = setup_oauth()

client = None
client_lock = asyncio.Lock()
active = {}
user_jobs = {}
MAX_GLOBAL = int(os.environ.get("MAX_JOBS", "2"))
MAX_PER_USER = 1
HLS_RE = re.compile(r"\.(m3u8|mpd)(?:$|[?#])", re.I)
TORRENT_MAX = int(os.environ.get("TORRENT_MAX_MB", "1536")) * 1048576
TORRENT_SECONDS = int(os.environ.get("TORRENT_SECONDS", "900"))
TORRENT_STALL = int(os.environ.get("TORRENT_STALL_SECONDS", "180"))
HLS_SECONDS = int(os.environ.get("HLS_SECONDS", "1200"))
torrent_slots = asyncio.Semaphore(1)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def scrub(text):
    """Never let the bot token or secrets reach a message or a log line."""
    t = str(text)
    for secret in (BOT_TOKEN, API_HASH, SECRET):
        if secret:
            t = t.replace(secret, "***")
    return t


def safe_url(url):
    """Reject non-http(s) URLs and hosts that resolve to private, loopback, link-local or metadata addresses."""
    if str(url).lower().startswith("magnet:"):
        if "xt=urn:btih:" not in str(url).lower():
            raise RuntimeError("blocked: that is not a valid magnet link")
        return url
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise RuntimeError("blocked: only plain http(s) links are allowed")
    host = u.hostname
    try:
        infos = socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise RuntimeError("download step failed: host not found")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or (ip.version == 6 and ip.ipv4_mapped and not ip.ipv4_mapped.is_global)):
            raise RuntimeError("blocked: that address is internal")
    return url


async def open_checked(session, url, hops=5):
    """GET with manual redirects so every hop is checked against safe_url."""
    for _ in range(hops + 1):
        safe_url(url)
        r = await session.get(url, allow_redirects=False)
        if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            url = urljoin(str(r.url), r.headers["Location"])
            r.release()
            continue
        return r
    raise RuntimeError("download step failed: too many redirects")


async def get_client():
    global client
    async with client_lock:
        if client is None:
            c = Client("nelli-media", API_ID, API_HASH, bot_token=BOT_TOKEN, in_memory=True)
            await c.start()
            client = c
        return client


async def bot_api(method, **payload):
    async with aiohttp.ClientSession() as s:
        async with s.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=payload) as r:
            try:
                return await r.json()
            except Exception:
                return {}


class Progress:
    def __init__(self, chat_id, msg_id, label):
        self.chat_id, self.msg_id, self.label, self.t = chat_id, msg_id, label, 0.0

    async def __call__(self, done, total):
        now = time.time()
        if now - self.t < 4 and done < total:
            return
        self.t = now
        pct = int(done * 100 / max(total, 1))
        print('PROG', pct, done // 1048576, flush=True)
        await bot_api("editMessageText", chat_id=self.chat_id, message_id=self.msg_id,
                      text=f"{self.label} {pct}% ({done // 1048576} / {total // 1048576} MB)")


def fname_from(url, headers):
    cd = headers.get("Content-Disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', cd)
    name = m.group(1) if m else os.path.basename(urlparse(url).path) or "file"
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r"[^\w .()\[\]+,@=-]", "_", name).lstrip(".").strip() or "file"
    return name[:120]


async def say(chat_id, reply_to, text):
    r = await bot_api("sendMessage", chat_id=chat_id, text=text, reply_to_message_id=reply_to,
                      allow_sending_without_reply=True)
    return (r.get("result") or {}).get("message_id", 0)


async def stream_job(job, msg_id):
    url, chat_id = job["url"], job["chat_id"]
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as s:
        r = await open_checked(s, url)
        async with r:
            if r.status >= 400:
                raise RuntimeError(f"download step failed: HTTP {r.status}")
            size = int(r.headers.get("Content-Length") or 0)
            if not size or r.headers.get("Content-Encoding"):
                return None  # unknown length: use the disk path
            if size > LIMIT:
                raise RuntimeError(f"too big: {size // 1048576} MB, my limit is {LIMIT // 1048576} MB")
            name = fname_from(str(r.url), r.headers)
            as_video = os.path.splitext(name)[1].lower() in VIDEO_EXT
            c = await get_client()
            await c.send_stream(peer(chat_id), r.content.iter_chunked(1048576), size, name,
                                as_video=as_video, mime_type=r.headers.get("Content-Type", "application/octet-stream").split(";")[0],
                                progress=Progress(chat_id, msg_id, "Uploading"), reply_to_message_id=job.get("reply_to"))
            return name


async def run(cmd, timeout=3600):
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError("step timed out")
    return p.returncode, out.decode("utf8", "replace"), err.decode("utf8", "replace")


async def disk_job(job, msg_id):
    url, chat_id, user = job["url"], job["chat_id"], str(job.get("user_id") or chat_id)
    folder = os.path.join(WORKDIR, user, str(int(time.time())))
    os.makedirs(folder, exist_ok=True)
    try:
        free = shutil.disk_usage(folder).free
        out = os.path.join(folder, "%(title).80s.%(ext)s")
        mode = job.get("mode", "video")
        cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--newline", "-o", out, "--max-filesize", str(min(LIMIT, free - 50 * 1048576))]
        if OAUTH_READY:
            cmd += ["--username", "oauth", "--password", ""]
        if mode == "audio":
            cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "m4a"]
        else:
            cmd += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
        safe_url(url)
        code, so, se = await run(cmd + ["--", url])
        if code != 0:
            low = se.lower()
            if "enter the code" in low or "google.com/device" in low:
                raise RuntimeError("YouTube login expired, needs re-approval")
            if any(m in low for m in BLOCK_MARKS):
                raise RuntimeError("yt-dlp blocked, try again")
            if "max-filesize" in se.lower() or "larger than" in se.lower():
                raise RuntimeError(f"download step failed: file larger than free disk ({free // 1048576} MB free) or the {LIMIT // 1048576} MB cap")
            code2, _, se2 = 1, "", ""
            # plain direct download fallback (VJ-style dl_button): aiohttp to disk
            return await direct_to_disk(job, msg_id, folder, free)
        files = sorted((os.path.join(folder, f) for f in os.listdir(folder)), key=os.path.getsize, reverse=True)
        if not files:
            raise RuntimeError("download step failed: nothing was saved")
        return await upload_file_path(job, msg_id, files[0])
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def direct_to_disk(job, msg_id, folder, free):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as s:
        r = await open_checked(s, job["url"])
        async with r:
            if r.status >= 400:
                raise RuntimeError(f"download step failed: HTTP {r.status}")
            name = fname_from(str(r.url), r.headers)
            path = os.path.join(folder, name)
            if os.path.dirname(os.path.realpath(path)) != os.path.realpath(folder):
                raise RuntimeError("blocked: bad file name")
            got = 0
            with open(path, "wb") as fh:
                async for ch in r.content.iter_chunked(1048576):
                    got += len(ch)
                    if got > min(LIMIT, free - 50 * 1048576):
                        raise RuntimeError(f"too big for the free disk ({free // 1048576} MB free) or over the cap")
                    fh.write(ch)
    return await upload_file_path(job, msg_id, path)


async def upload_file_path(job, msg_id, path):
    c = await get_client()
    name = os.path.basename(path)
    prog = Progress(job["chat_id"], msg_id, "Uploading")
    ext = os.path.splitext(name)[1].lower()
    if ext in VIDEO_EXT:
        await c.send_video(peer(job["chat_id"]), path, caption=name, progress=prog)
    else:
        await c.send_document(peer(job["chat_id"]), path, caption=name, progress=prog)
    return name



def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def biggest_file(folder):
    best = None
    for root, _dirs, files in os.walk(folder):
        for f in files:
            p = os.path.join(root, f)
            if f.endswith(".aria2"):
                continue
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            if not best or size > best[1]:
                best = (p, size)
    return best


async def hls_download(url, folder, cap, seconds):
    """Download an HLS or DASH stream with ffmpeg (already in the image)."""
    os.makedirs(folder, exist_ok=True)
    out = os.path.join(folder, "stream.mp4")
    base = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-user_agent", UA,
            "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
            "-rw_timeout", "30000000", "-i", url, "-c", "copy", "-fs", str(cap)]
    last = ""
    for extra in (["-bsf:a", "aac_adtstoasc"], []):
        code, so, se = await run(base + extra + [out], timeout=seconds)
        last = (se or so or "").strip()
        if os.path.exists(out) and os.path.getsize(out) > 0:
            if os.path.getsize(out) >= cap - 65536:
                raise RuntimeError("that stream is bigger than my %d MB cap" % (cap // 1048576))
            return out
    raise RuntimeError("stream download failed: " + (last[:200] or "ffmpeg could not read it"))


async def torrent_download(url, folder, cap, seconds, stall):
    """Fetch a magnet or .torrent with aria2c, with a size cap and a wall-clock cap."""
    os.makedirs(folder, exist_ok=True)
    cmd = ["aria2c", "--dir", folder, "--seed-time=0", "--file-allocation=none",
           "--summary-interval=0", "--console-log-level=warn", "--download-result=hide",
           "--max-concurrent-downloads=1", "--bt-stop-timeout=%d" % stall,
           "--bt-save-metadata=false", "--bt-enable-lpd=false", "--follow-torrent=mem",
           "--user-agent", UA, "--", url]
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def watch():
        while p.returncode is None:
            await asyncio.sleep(5)
            if dir_size(folder) > cap:
                p.kill()
                return "size"
        return None

    mon = asyncio.ensure_future(watch())
    try:
        out, err = await asyncio.wait_for(p.communicate(), seconds)
    except asyncio.TimeoutError:
        p.kill()
        await p.communicate()
        raise RuntimeError("the torrent did not finish in %d minutes. The free server is slow; try a smaller one." % (seconds // 60))
    finally:
        if not mon.done():
            mon.cancel()
    if mon.done() and mon.exception() is None and mon.result() == "size":
        raise RuntimeError("that torrent is bigger than my %d MB cap (stopped after %d MB)"
                           % (cap // 1048576, dir_size(folder) // 1048576))
    err = (err or b"").decode("utf8", "replace")
    best = biggest_file(folder)
    if not best or best[1] == 0:
        low = err.lower()
        if "no peers" in low or "errorcode=1" in low or "timeout" in low:
            raise RuntimeError("no peers answered. The magnet may be dead or the tracker is down.")
        raise RuntimeError("torrent download failed: " + (err.strip().splitlines()[-1][:200] if err.strip() else "aria2 got nothing"))
    return best[0]


async def hls_job(job, msg_id):
    folder = os.path.join(WORKDIR, str(job.get("user_id") or job["chat_id"]), str(int(time.time())))
    try:
        free = shutil.disk_usage(WORKDIR).free
        cap = min(LIMIT, free - 50 * 1048576)
        path = await hls_download(job["url"], folder, cap, HLS_SECONDS)
        return await upload_file_path(job, msg_id, path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def torrent_job(job, msg_id):
    if torrent_slots.locked():
        await bot_api("editMessageText", chat_id=job["chat_id"], message_id=msg_id,
                      text="One torrent at a time on this server. Send this again when the running one finishes.")
        raise RuntimeError("busy: a torrent is already running")
    async with torrent_slots:
        folder = os.path.join(WORKDIR, str(job.get("user_id") or job["chat_id"]), "torrent-" + str(int(time.time())))
        try:
            free = shutil.disk_usage(WORKDIR).free
            cap = min(TORRENT_MAX, LIMIT, free - 100 * 1048576)
            path = await torrent_download(job["url"], folder, cap, TORRENT_SECONDS, TORRENT_STALL)
            return await upload_file_path(job, msg_id, path)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


async def handle_job(job):
    chat_id, reply_to = job["chat_id"], job.get("reply_to")
    msg_id = await say(chat_id, reply_to, "Starting...")
    try:
        done = None
        low = job["url"].lower()
        if low.startswith("magnet:") or urlparse(job["url"]).path.lower().endswith(".torrent"):
            done = await torrent_job(job, msg_id)
        elif HLS_RE.search(job["url"]):
            done = await hls_job(job, msg_id)
        elif not YTDLP_HOSTS.search(job["url"]) and job.get("mode") != "audio":
            done = await stream_job(job, msg_id)
        if done is None:
            done = await disk_job(job, msg_id)
        print("DONE", done, flush=True)
        await bot_api("editMessageText", chat_id=chat_id, message_id=msg_id, text=f"Done: {done}")
    except Exception as e:  # noqa: BLE001
        print("FAIL", scrub(repr(e)), flush=True)
        await bot_api("editMessageText", chat_id=chat_id, message_id=msg_id, text=f"Failed: {scrub(e)[:300]}")
    finally:
        active.pop(job["id"], None)
        user_jobs[job["user_id"]] = max(0, user_jobs.get(job["user_id"], 1) - 1)


async def post_job(req):
    if not SECRET or not hmac.compare_digest(req.headers.get("x-key", "").encode(), SECRET.encode()):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        job = await req.json()
        job = {"url": str(job["url"])[:2000], "chat_id": int(job["chat_id"]), "reply_to": int(job["reply_to"]) if job.get("reply_to") else None,
               "user_id": int(job.get("user_id") or job["chat_id"]), "mode": "audio" if job.get("mode") == "audio" else "video"}
        safe_url(job["url"])
    except RuntimeError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception:
        return web.json_response({"error": "bad job"}, status=400)
    if len(active) >= MAX_GLOBAL or user_jobs.get(job["user_id"], 0) >= MAX_PER_USER:
        return web.json_response({"error": "busy"}, status=429)
    user_jobs[job["user_id"]] = user_jobs.get(job["user_id"], 0) + 1
    job["id"] = f"{job['chat_id']}-{int(time.time() * 1000)}"
    active[job["id"]] = asyncio.ensure_future(handle_job(job))
    return web.json_response({"ok": True, "id": job["id"]})


# ---------------------------------------------------------------- PDF toolkit
PDF_MAX = 25 * 1048576
pdf_slots = asyncio.Semaphore(2)


async def tg_download(file_id, dest):
    info = await bot_api("getFile", file_id=file_id)
    fp = (info.get("result") or {}).get("file_path")
    if not fp:
        raise RuntimeError("Telegram would not give me that file")
    url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
        async with s.get(url) as r:
            if r.status != 200:
                raise RuntimeError("Telegram download failed")
            with open(dest, "wb") as f:
                async for chunk in r.content.iter_chunked(65536):
                    f.write(chunk)
    if os.path.getsize(dest) > PDF_MAX:
        raise RuntimeError("That file is bigger than 25 MB")
    return dest


async def tg_send_document(chat_id, path, filename, mime, caption=None, reply_to=None):
    form = aiohttp.FormData()
    form.add_field("chat_id", str(chat_id))
    if caption:
        form.add_field("caption", caption[:900])
    if reply_to:
        form.add_field("reply_parameters", json.dumps({"message_id": reply_to, "allow_sending_without_reply": True}))
    with open(path, "rb") as fh:
        form.add_field("document", fh, filename=filename, content_type=mime)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
            async with s.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument", data=form) as r:
                try:
                    return await r.json()
                except Exception:
                    return {}


async def post_pdf(req):
    if not SECRET or not hmac.compare_digest(req.headers.get("x-key", "").encode(), SECRET.encode()):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await req.json()
    except Exception:
        return web.json_response({"error": "bad body"}, status=400)
    op = str(body.get("op") or "")
    params = body.get("params") or {}
    if op not in OPS:
        return web.json_response({"error": "unknown op"}, status=400)
    chat_id = body.get("chat_id")
    reply_to = body.get("reply_to")
    tmp = tempfile.mkdtemp(prefix="pdf-", dir=WORKDIR if os.path.isdir(WORKDIR) else "/tmp")
    try:
        paths = []
        fids = body.get("file_ids") or ([body.get("file_id")] if body.get("file_id") else [])
        for i, fid in enumerate(fids[:8]):
            dest = os.path.join(tmp, f"in{i}.pdf")
            await tg_download(str(fid), dest)
            paths.append(dest)
        for i, item in enumerate((body.get("files_b64") or [])[:8]):
            raw = base64.b64decode(item)
            if len(raw) > PDF_MAX:
                return web.json_response({"error": "too big"}, status=413)
            dest = os.path.join(tmp, f"in{i}.pdf")
            with open(dest, "wb") as f:
                f.write(raw)
            paths.append(dest)
        b64 = body.get("file_b64")
        if not paths and b64:
            raw = base64.b64decode(b64)
            if len(raw) > PDF_MAX:
                return web.json_response({"error": "too big"}, status=413)
            dest = os.path.join(tmp, "in0.pdf")
            with open(dest, "wb") as f:
                f.write(raw)
            paths.append(dest)
        if not paths:
            return web.json_response({"error": "no input file"}, status=400)
        async with pdf_slots:
            data, filename, mime = await asyncio.to_thread(run_pdf_op, op, paths, params)
        out_path = os.path.join(tmp, filename)
        with open(out_path, "wb") as f:
            f.write(data)
        if not chat_id:
            return web.Response(body=data, content_type=mime,
                                headers={"Content-Disposition": f'attachment; filename="{filename}"'})
        res = await tg_send_document(int(chat_id), out_path, filename, mime,
                                     caption=body.get("caption") or None,
                                     reply_to=int(reply_to) if reply_to else None)
        if not res.get("ok"):
            return web.json_response({"error": "telegram send failed", "detail": str(res)[:300]}, status=502)
        return web.json_response({"ok": True, "file": filename, "bytes": len(data)})
    except PdfError as e:
        if chat_id:
            await say(int(chat_id), int(reply_to) if reply_to else None, str(e))
            return web.json_response({"ok": False, "error": str(e)}, status=200)
        return web.json_response({"error": str(e)}, status=400)
    except RuntimeError as e:
        if chat_id:
            await say(int(chat_id), int(reply_to) if reply_to else None, str(e))
            return web.json_response({"ok": False, "error": str(e)}, status=200)
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        print("PDFERR", scrub(str(e))[:200], flush=True)
        return web.json_response({"error": "pdf operation failed"}, status=500)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


ocr_slots = asyncio.Semaphore(1)


async def post_ocr(req):
    if not SECRET or not hmac.compare_digest(req.headers.get("x-key", "").encode(), SECRET.encode()):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await req.json()
    except Exception:
        return web.json_response({"error": "bad body"}, status=400)
    chat_id = body.get("chat_id")
    reply_to = body.get("reply_to")
    lang = str(body.get("lang") or "auto")
    tmp = tempfile.mkdtemp(prefix="ocr-", dir=WORKDIR if os.path.isdir(WORKDIR) else "/tmp")
    try:
        paths = []
        fids = body.get("file_ids") or ([body.get("file_id")] if body.get("file_id") else [])
        for i, fid in enumerate(fids[:4]):
            dest = os.path.join(tmp, f"in{i}")
            await tg_download(str(fid), dest)
            paths.append(dest)
        b64 = body.get("file_b64")
        if not paths and b64:
            raw = base64.b64decode(b64)
            if len(raw) > PDF_MAX:
                return web.json_response({"error": "too big"}, status=413)
            dest = os.path.join(tmp, "in0")
            with open(dest, "wb") as f:
                f.write(raw)
            paths.append(dest)
        if not paths:
            return web.json_response({"error": "no input file"}, status=400)
        async with ocr_slots:
            text, meta = await asyncio.to_thread(ocr_text, paths, lang)
        meta["ok"] = True
        meta["text"] = text
        if not chat_id:
            if len(text) > 400000:
                text = text[:400000]
                meta["text"] = text
            return web.json_response(meta)

        cid = int(chat_id)
        rt = int(reply_to) if reply_to else None
        if meta.get("note"):
            await say(cid, rt, meta["note"])
        if not text.strip():
            await say(cid, rt, "I found no readable text in that file.")
            return web.json_response({"ok": True, "chars": 0, "pages": meta.get("pages", 0)})
        sent = 0
        rest = text
        while rest and sent < 3:
            piece = rest[:3800]
            if sent == 2 and len(rest) > 3800:
                cut = piece.rfind("\n")
                if cut > 2000:
                    piece = piece[:cut]
            await say(cid, rt if sent == 0 else None, piece)
            rest = rest[len(piece):].lstrip()
            sent += 1
        if rest.strip():
            out_path = os.path.join(tmp, "text.txt")
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(text)
            await tg_send_document(cid, out_path, "text.txt", "text/plain",
                                   caption="The full text, %d characters." % len(text),
                                   reply_to=rt)
        if meta.get("truncated"):
            await say(cid, None, "That file was long, so I read the first %d pages." % meta.get("pages", 0))
        return web.json_response({"ok": True, "chars": len(text), "pages": meta.get("pages", 0),
                                  "ocr_pages": meta.get("ocr_pages", 0), "lang": meta.get("lang")})
    except PdfError as e:
        if chat_id:
            await say(int(chat_id), int(reply_to) if reply_to else None, str(e))
            return web.json_response({"ok": False, "error": str(e)}, status=200)
        return web.json_response({"error": str(e)}, status=400)
    except RuntimeError as e:
        if chat_id:
            await say(int(chat_id), int(reply_to) if reply_to else None, str(e))
            return web.json_response({"ok": False, "error": str(e)}, status=200)
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        print("OCRERR", scrub(str(e))[:200], flush=True)
        return web.json_response({"error": "ocr failed"}, status=500)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def post_probe(req):
    if not SECRET or not hmac.compare_digest(req.headers.get("x-key", "").encode(), SECRET.encode()):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await req.json()
        url = str(body["url"])[:2000]
        safe_url(url)
    except Exception:
        return web.json_response({"error": "bad url"}, status=400)
    seconds = int(body.get("seconds") or 120)
    cap = int(body.get("max_mb") or 200) * 1048576
    folder = tempfile.mkdtemp(prefix="probe-", dir=WORKDIR if os.path.isdir(WORKDIR) else "/tmp")
    started = time.time()
    kind = "torrent" if (url.lower().startswith("magnet:") or urlparse(url).path.lower().endswith(".torrent")) else ("hls" if HLS_RE.search(url) else "direct")
    try:
        if kind == "torrent":
            path = await torrent_download(url, folder, cap, seconds, min(60, seconds))
        elif kind == "hls":
            path = await hls_download(url, folder, cap, seconds)
        else:
            return web.json_response({"error": "probe handles magnet and hls/mpd links"}, status=400)
        return web.json_response({"ok": True, "kind": kind, "name": os.path.basename(path),
                                  "bytes": os.path.getsize(path), "seconds": round(time.time() - started, 1)})
    except RuntimeError as e:
        return web.json_response({"ok": False, "kind": kind, "error": str(e), "seconds": round(time.time() - started, 1)})
    except Exception as e:
        print("PROBEERR", scrub(str(e))[:200], flush=True)
        return web.json_response({"ok": False, "kind": kind, "error": "probe failed"}, status=500)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def health(req):
    du = shutil.disk_usage(WORKDIR if os.path.isdir(WORKDIR) else "/tmp")
    return web.json_response({"ok": True, "build": BUILD, "jobs": len(active), "disk_free_mb": du.free // 1048576,
                              "disk_total_mb": du.total // 1048576, "limit_mb": LIMIT // 1048576})


async def main():
    os.makedirs(WORKDIR, exist_ok=True)
    app = web.Application(client_max_size=32 * 1048576)
    app.add_routes([web.get("/health", health), web.post("/job", post_job), web.post("/pdf", post_pdf), web.post("/ocr", post_ocr), web.post("/probe", post_probe)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", "10000"))).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
