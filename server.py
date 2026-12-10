"""Nelli AI media service: URL -> Telegram file up to ~1.95 GiB over MTProto (Py-Gram).

Two paths, VJ-style where a disk is needed:
  stream: direct URL with Content-Length, bytes go from the download straight into the upload, no disk.
  disk:   yt-dlp or unknown length, per-user folder, download, upload, delete.
"""
import asyncio, ipaddress, json, os, re, shutil, socket, time, hmac
from urllib.parse import urlparse, urljoin
import aiohttp
from aiohttp import web
from pygram import Client
from pygram.media import MAX_UPLOAD
from pygram.raw import types as rtypes


def peer(chat_id):
    """Bots may message a user who started the bot with access_hash 0."""
    return rtypes.InputPeerUser(user_id=chat_id, access_hash=0) if isinstance(chat_id, int) and chat_id > 0 else chat_id


SECRET = os.environ.get("MEDIA_SECRET", "")
API_ID = int(os.environ.get("TG_API_ID", "0"))
API_HASH = os.environ.get("TG_API_HASH", "")
BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
WORKDIR = os.environ.get("JOB_DIR", "/tmp/jobs")
LIMIT = int(os.environ.get("MAX_BYTES", str(MAX_UPLOAD)))
YTDLP_HOSTS = re.compile(r"(youtube\.com|youtu\.be|vimeo\.com|instagram\.com|tiktok\.com|twitter\.com|x\.com|facebook\.com|reddit\.com|soundcloud\.com|dailymotion\.com)", re.I)
BLOCK_MARKS = ("sign in to confirm", "not a bot", "http error 403", "please sign in", "confirm you")
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".avi"}

client = None
client_lock = asyncio.Lock()
active = {}
user_jobs = {}
MAX_GLOBAL = int(os.environ.get("MAX_JOBS", "2"))
MAX_PER_USER = 1


def scrub(text):
    """Never let the bot token or secrets reach a message or a log line."""
    t = str(text)
    for secret in (BOT_TOKEN, API_HASH, SECRET):
        if secret:
            t = t.replace(secret, "***")
    return t


def safe_url(url):
    """Reject non-http(s) URLs and hosts that resolve to private, loopback, link-local or metadata addresses."""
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
        if mode == "audio":
            cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "m4a"]
        else:
            cmd += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
        safe_url(url)
        code, so, se = await run(cmd + ["--", url])
        if code != 0:
            if any(m in se.lower() for m in BLOCK_MARKS):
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


async def handle_job(job):
    chat_id, reply_to = job["chat_id"], job.get("reply_to")
    msg_id = await say(chat_id, reply_to, "Starting...")
    try:
        done = None
        if not YTDLP_HOSTS.search(job["url"]) and job.get("mode") != "audio":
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


async def health(req):
    du = shutil.disk_usage(WORKDIR if os.path.isdir(WORKDIR) else "/tmp")
    return web.json_response({"ok": True, "jobs": len(active), "disk_free_mb": du.free // 1048576,
                              "disk_total_mb": du.total // 1048576, "limit_mb": LIMIT // 1048576})


async def main():
    os.makedirs(WORKDIR, exist_ok=True)
    app = web.Application(client_max_size=4096)
    app.add_routes([web.get("/health", health), web.post("/job", post_job)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", "10000"))).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
