import { reply, clearHistory, getUser, oneShot, quotaText, generateImage, isImageRequest, editImage, transcribe, speak, kbAdd, kbClear, fetchDoc, listDocs, clearDocs, looksLikeReminder, parseReminder, addReminder, pdfIntent, pdfRemote, ocrRemote, setLastPdf, pushPdf, getLastPdf, getPdfStack, clearPdfStack } from "./lib.mjs";

const TG = process.env.TELEGRAM_BOT_TOKEN;
const SECRET = process.env.TELEGRAM_WEBHOOK_SECRET;
const BOT_ID = 9184687590;
const BOT_USER = "NelliAI_bot";
const MEDIA_URL = (process.env.MEDIA_URL || "").replace(/\/$/, "");
const MEDIA_SECRET = process.env.MEDIA_SECRET || "";

const URL_RE = /https?:\/\/[^\s<>"']+/i;
const DL_RE = /(\bdownload\b|\bdl\b|\bthai\b|\beduth|\btharu\b|\bedu\b|\bupload\b|\bfetch\b|\bsave\b|\bvideo\b|\bsong\b|\bmp3\b|\bmp4\b|\b4k\b|\bfull\s*hd\b|\baudio\b)/i;

function isDownloadAsk(text) {
  const m = String(text).match(URL_RE);
  if (!m) return null;
  const rest = String(text).replace(m[0], " ").trim();
  if (DL_RE.test(rest)) return m[0];
  if (!rest) return m[0];
  return null;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function startDownload(job, context) {
  // Wake a sleeping free instance first; it can take up to a minute to boot.
  const work = (async () => {
    for (let i = 0; i < 12; i++) {
      try { const h = await fetch(MEDIA_URL + "/health", { signal: AbortSignal.timeout(8000) }); if (h.ok) break; } catch {}
      await sleep(4000);
    }
    try {
      const r = await fetch(MEDIA_URL + "/job", {
        method: "POST",
        headers: { "content-type": "application/json", "x-key": MEDIA_SECRET },
        body: JSON.stringify(job),
        signal: AbortSignal.timeout(15000),
      });
      return r.ok ? "ok" : (r.status === 429 ? "busy" : "fail");
    } catch { return "fail"; }
  })();
  if (context && typeof context.waitUntil === "function") {
    context.waitUntil(work);
    return "started";
  }
  return await work;
}

const LANGS = [
  ["English", "english"], ["Manglish", "manglish"], ["മലയാളം", "Malayalam"],
  ["हिन्दी", "Hindi"], ["தமிழ்", "Tamil"], ["العربية", "Arabic"]
];

async function tg(method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${TG}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({}));
}

function clean(text) {
  return String(text).replace(/\*\*/g, "").replace(/^#+\s*/gm, "").trim();
}

async function send(chatId, text, replyTo, extra) {
  const body = { chat_id: chatId, text: clean(text), ...(extra || {}) };
  if (replyTo) body.reply_parameters = { message_id: replyTo, allow_sending_without_reply: true };
  await tg("sendMessage", body);
}

function pickMedia(msg) {
  if (Array.isArray(msg.photo) && msg.photo.length) return { kind: "photo", fileId: msg.photo[msg.photo.length - 1].file_id };
  if (msg.document && /^image\//.test(msg.document.mime_type || "")) return { kind: "photo", fileId: msg.document.file_id };
  if (msg.voice) return { kind: "voice", fileId: msg.voice.file_id };
  if (msg.audio) return { kind: "voice", fileId: msg.audio.file_id };
  if (msg.video_note) return { kind: "voice", fileId: msg.video_note.file_id };
  return null;
}

async function fetchMedia(fileId) {
  const info = await tg("getFile", { file_id: fileId });
  const fp = info && info.result && info.result.file_path;
  if (!fp) return null;
  const r = await fetch("https://api.telegram.org/file/bot" + TG + "/" + fp);
  if (!r.ok) return null;
  const buf = Buffer.from(await r.arrayBuffer());
  if (buf.length > 8 * 1024 * 1024) return { tooBig: true };
  var mime = "application/octet-stream";
  if (/\.jpe?g$/i.test(fp)) mime = "image/jpeg";
  else if (/\.png$/i.test(fp)) mime = "image/png";
  else if (/\.webp$/i.test(fp)) mime = "image/webp";
  else if (/\.ogg$/i.test(fp) || /\.oga$/i.test(fp)) mime = "audio/ogg";
  else if (/\.mp3$/i.test(fp)) mime = "audio/mp3";
  else if (/\.m4a$/i.test(fp)) mime = "audio/mp4";
  else if (/\.wav$/i.test(fp)) mime = "audio/wav";
  else if (/\.flac$/i.test(fp)) mime = "audio/flac";
  return { mime: mime, data: buf.toString("base64") };
}

async function sendPhoto(chatId, base64, replyTo, caption) {
  try {
    const bytes = Buffer.from(base64, "base64");
    const fd = new FormData();
    fd.append("chat_id", String(chatId));
    if (caption) fd.append("caption", String(caption).slice(0, 900));
    if (replyTo) fd.append("reply_parameters", JSON.stringify({ message_id: replyTo, allow_sending_without_reply: true }));
    fd.append("photo", new Blob([bytes], { type: "image/jpeg" }), "nelli.jpg");
    await fetch("https://api.telegram.org/bot" + TG + "/sendPhoto", { method: "POST", body: fd });
  } catch (e) {}
}

async function sendAudioFile(chatId, base64, replyTo, caption) {
  try {
    const bytes = Buffer.from(base64, "base64");
    const fd = new FormData();
    fd.append("chat_id", String(chatId));
    if (caption) fd.append("caption", String(caption).slice(0, 900));
    if (replyTo) fd.append("reply_parameters", JSON.stringify({ message_id: replyTo, allow_sending_without_reply: true }));
    fd.append("audio", new Blob([bytes], { type: "audio/mpeg" }), "nelli.mp3");
    const r = await fetch("https://api.telegram.org/bot" + TG + "/sendAudio", { method: "POST", body: fd });
    const j = await r.json().catch(() => ({}));
    return !!(j && j.ok);
  } catch (e) { return false; }
}

function helpText() {
  return [
    "Nelli AI. Type a question, I answer short.",
    "",
    "/start — start",
    "/reset — clear our chat memory",
    "/forget — clear the notes you asked me to save",
    "/docs — list the documents you sent me",
    "/pdf — PDF tools and OCR",
    "/forgetdocs — clear those documents",
    "/help — this list",
    "",
    "In groups, tag me or reply to my message. Inline: type @" + BOT_USER + " <question> in any chat."
  ].join("\n");
}

const PDF_HELP = [
  "PDF tools. Send a PDF, then say what you want:",
  "",
  "ocr — read the text out (English + Malayalam)",
  "split 1-3 — keep those pages",
  "remove 2 — drop those pages",
  "rotate 90 — rotate pages",
  "compress — smaller file",
  "jpg — pages as images",
  "protect 1234 — add a password",
  "unlock 1234 — remove the password",
  "watermark DRAFT — stamp text on every page",
  "replace 'old text' with 'new text'",
  "add text 'note' page 1",
  "merge — join the PDFs you sent in the last two hours",
  "",
  "For OCR you can also send a photo of a document and say ocr.",
].join("\n");

async function handleMessage(msg, context) {
  const from = msg.from || {};
  const chat = msg.chat || {};
  const userId = from.id;
  const chatId = chat.id;
  const text = (msg.text || msg.caption || "").trim();
  const media = pickMedia(msg);
  const isPrivate = chat.type === "private";
  const isGroup = chat.type === "group" || chat.type === "supergroup";

  const profile = await getUser(userId, chatId);
  

  if (isGroup) {
    const mentioned = text.includes("@" + BOT_USER) || (msg.reply_to_message && msg.reply_to_message.from && msg.reply_to_message.from.id === BOT_ID);
    if (!mentioned) return;
  }

  if (msg.document && !/^image\//.test((msg.document.mime_type || ""))) {
    if (isGroup) {
      await send(chatId, "Documents only work in DM. Open @NelliAI_bot and send it there.", msg.message_id);
      return;
    }
    const fname = msg.document.file_name || "document";
    const size = Number(msg.document.file_size || 0);
    if (size > 19 * 1024 * 1024) {
      await send(chatId, "That file is over 19 MB, the Telegram limit for me. Try a smaller one.", msg.message_id);
      return;
    }
    const isPdf = /pdf/i.test(msg.document.mime_type || "") || /\.pdf$/i.test(fname);
    if (isPdf) {
      const rec = { file_id: msg.document.file_id, name: fname, ms: Date.now() };
      await setLastPdf(userId, rec);
      await pushPdf(userId, rec);
    }
    await send(chatId, "Reading " + fname + ". Give me a moment." + (isPdf ? "\n\nPDF tools: split 1-3 · rotate 90 · compress · jpg · protect 1234 · unlock 1234 · watermark DRAFT · replace a with b · add text ... · ocr" : ""), msg.message_id);
    try {
      await fetch("https://nelli-ai-bot.netlify.app/.netlify/functions/indexdoc-background", {
        method: "POST",
        headers: { "content-type": "application/json", "x-key": SECRET },
        body: JSON.stringify({
          file_id: msg.document.file_id,
          name: fname,
          mime: msg.document.mime_type || "",
          user_id: String(userId),
          chat_id: String(chatId),
        }),
      });
    } catch (e) {}
    return;
  }

  if (!text && !media) {
    if (isPrivate) await send(chatId, "I can read text, photos and voice notes. Stickers and files I can't open.", msg.message_id);
    return;
  }

  let bare = text.replace(new RegExp("@" + BOT_USER, "g"), "").trim();
  if (bare.length > 3000) bare = bare.slice(0, 3000) + "\n\n[The message was cut at 3000 characters. If that matters, say so in one short line.]";

  if (/^\/start\b/i.test(bare)) { await send(chatId, "Nelli AI here. Ask me anything, I keep it short.\n\n" + helpText(), msg.message_id); return; }
  if (/^\/help\b/i.test(bare)) { await send(chatId, helpText(), msg.message_id); return; }
  if (/^\/reset\b/i.test(bare)) {
    await clearHistory(userId, chatId);
    await send(chatId, "Done, memory cleared. Fresh start.", msg.message_id);
    return;
  }
  if (/^\/docs\b/i.test(bare)) {
    const docs = await listDocs(userId);
    await send(chatId, docs.length
      ? "Your documents:\n" + docs.map((d, i) => (i + 1) + ". " + d.name + " (" + d.chunks + " pieces)").join("\n") + "\n\n/forgetdocs clears them."
      : "No documents yet. Send me a PDF or a text file and I will index it.", msg.message_id);
    return;
  }
  if (/^\/forgetdocs\b/i.test(bare)) {
    const r = await clearDocs(userId);
    await send(chatId, r.docs
      ? "Deleted " + r.docs + " document" + (r.docs === 1 ? "" : "s") + ", " + r.chunks + " stored piece" + (r.chunks === 1 ? "" : "s") + " and about " + r.chars + " characters of extracted text. Nothing of them is left."
      : "There were no documents saved.", msg.message_id);
    return;
  }
  if (/^\/pdf\b/i.test(bare)) {
    await send(chatId, PDF_HELP, msg.message_id);
    return;
  }
  if (/^\/forget\b/i.test(bare)) {
    await kbClear(userId);
    await send(chatId, "Saved notes cleared. Chat memory is still there, /reset clears that.", msg.message_id);
    return;
  }
  if (bare.startsWith("/")) { await send(chatId, "I don't know that command. /help shows what I can do.", msg.message_id); return; }

  if (/\b(remember (this|that|it)|save (this|that)|note (this|that)|orkkuk|orma vekk|manassilakk)\b/i.test(bare)) {
    const link = (bare.match(/https?:\/\/\S+/) || [])[0];
    let text = "", src = "saved from chat";
    if (link) {
      const d = await fetchDoc(link);
      if (d && d.text) { text = d.text; src = link; }
    }
    if (!text) text = bare.replace(/^\s*(please\s+)?(remember|save|note)\s+(this|that|it)?\s*[:,-]?\s*/i, "").replace(/^\s*(orkkuk|orma vekk|manassilakk)\s*[:,-]?\s*/i, "").trim();
    if (!text) text = bare;
    const n = await kbAdd(userId, text, src);
    await send(chatId, n ? "Saved. I will bring it up when it is relevant." : "I could not save that one. Send a link, or a longer piece of text.", msg.message_id);
    return;
  }

  if (!media && MEDIA_URL) {
    const pi = pdfIntent(bare);
    if (pi) {
      const last = await getLastPdf(userId);
      if (!last && !/pdf/i.test(bare) && pi.op !== "merge") { /* not about a stored PDF, let the normal chat handle it */ }
      else {
      if (pi.op === "merge") {
        const stack = await getPdfStack(userId);
        if (!stack || stack.length < 2) { await send(chatId, "Send me two or more PDFs first, then say merge.", msg.message_id); return; }
        await send(chatId, "Merging " + stack.length + " PDFs. Give me a moment.", msg.message_id);
        const work = async () => { await pdfRemote("merge", {}, stack.map((x) => x.file_id), chatId, msg.message_id); await clearPdfStack(userId); };
        if (context && typeof context.waitUntil === "function") { context.waitUntil(work()); return; }
        await work();
        return;
      }
      if (!last || !last.file_id) { await send(chatId, "Send me the PDF first, then say that.", msg.message_id); return; }
      if (pi.op === "ocr") {
        await send(chatId, "Reading the text out. Give me a moment.", msg.message_id);
        const work = async () => { await ocrRemote({ file_id: last.file_id, lang: "auto", chat_id: chatId, reply_to: msg.message_id }); };
        if (context && typeof context.waitUntil === "function") { context.waitUntil(work()); return; }
        await work();
        return;
      }
      await send(chatId, "Working on " + last.name + ". Give me a moment.", msg.message_id);
      const work = async () => { await pdfRemote(pi.op, pi.params || {}, [last.file_id], chatId, msg.message_id); };
      if (context && typeof context.waitUntil === "function") { context.waitUntil(work()); return; }
      await work();
      return;
      }
    }
  }

  if (media && media.kind === "photo" && media.fileId && MEDIA_URL &&
      /\b(ocr|scan(ned)?|text\s*(eduth|extract|edukkan|edukku)|ithil\s*ninnu\s*text|read\s+(this|the)\s*(image|photo|document|page)|document|invoice|bill|statement|receipt|aadhaar|aadhar|pan card|passport|licence|license|cheque|passbook|certificate|what does (this|it) say|enthu ezhuthiyirikkunnu)\b/i.test(bare)) {
    await send(chatId, "Reading the text. Give me a moment.", msg.message_id);
    const work = async () => { await ocrRemote({ file_id: media.fileId, lang: "auto", chat_id: chatId, reply_to: msg.message_id }); };
    if (context && typeof context.waitUntil === "function") { context.waitUntil(work()); return; }
    await work();
    return;
  }

  if (!media && looksLikeReminder(bare)) {
    const rem = await parseReminder(bare);
    if (rem) {
      await addReminder(userId, chatId, rem.task, rem.when_iso, rem.ms);
      const when = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(new Date(rem.ms));
      await send(chatId, "Okay, I will remind you on " + when + " IST: " + rem.task, msg.message_id);
      return;
    }
  }

  const dlUrl = !media && isDownloadAsk(bare);
  if (dlUrl && MEDIA_URL) {
    if (isGroup) {
      await send(chatId, "Big files only work in DM. Open @NelliAI_bot and send me the link there.", msg.message_id);
      return;
    }
    await send(chatId, "Downloading. I will send it here when it is ready.", msg.message_id);
    const state = await startDownload({ url: dlUrl, chat_id: chatId, reply_to: msg.message_id, user_id: userId, mode: "video" }, context);
    if (state === "busy") await send(chatId, "One download is already running. Send this again in a minute.", msg.message_id);
    else if (state === "fail") await send(chatId, "Downloader is waking up. Send the link again in about a minute.", msg.message_id);
    return;
  }

  var mediaPayload = null;
  if (media) {
    const got = await fetchMedia(media.fileId);
    if (!got) { await send(chatId, "I couldn't open that one, try sending it again.", msg.message_id); return; }
    if (got.tooBig) { await send(chatId, "That one is too big for me. Try a smaller photo or a shorter voice note.", msg.message_id); return; }
    mediaPayload = got;
  }
  if (media && media.kind === "voice" && mediaPayload && mediaPayload.data) {
    const tr = await transcribe(mediaPayload.data, mediaPayload.mime);
    if (tr) {
      bare = (bare ? bare + "\n\n" : "") + "[Voice note, transcribed]: " + tr;
      mediaPayload = null;
    }
  }
  if (media && media.kind === "voice" && !bare) bare = "Listen to this voice note and answer or act on what is said. Keep it short.";

  if (mediaPayload && mediaPayload.mime && /^image\//.test(mediaPayload.mime) && media && media.kind === "photo" &&
      /(\baakku\b|aakki|\bmaattu|\bmatti|\bedit\b|\bchange\b|\bremove\b|\badd\b|\bput\b|\bmake\b|\bturn\b|\bcoat\b|\bsuit\b|\bbackground\b|\bcartoon\b|\banime\b)/i.test(bare)) {
    await tg("sendChatAction", { chat_id: chatId, action: "upload_photo" });
    const ed = await editImage(bare, mediaPayload.data, mediaPayload.mime);
    if (ed.data) {
      await sendPhoto(chatId, ed.data, msg.message_id, "Free editor, so the face can drift a little from the original.");
      return;
    }
    await send(chatId, ed.message || "I could not edit that photo right now.", msg.message_id);
    return;
  }
  if (mediaPayload == null && isImageRequest(bare)) {
    const img = await generateImage(bare, userId);
    if (img.data) {
      await sendPhoto(chatId, img.data, msg.message_id, bare.slice(0, 200));
      return;
    }
    await send(chatId, img.message || "I could not make that image right now.", msg.message_id);
    return;
  }
  try {
    const answer = await reply(bare, { userId, chatId, image: mediaPayload });
    const wantsVoice = (media && media.kind === "voice") || /\b(voice|voice reply|audio reply|parayan|parayoo|kelkan|kettu)\b/i.test(bare);
    if (wantsVoice) {
      const sp = await speak(answer);
      if (sp && await sendAudioFile(chatId, sp.data, msg.message_id, answer)) return;
    }
    await send(chatId, answer, msg.message_id);
  } catch (e) {
    await send(chatId, quotaText(e), msg.message_id);
  }
}



async function handleInline(q) {
  const text = String(q.query || "").trim();
  if (!text) return;
  const userId = q.from && q.from.id;
  let answer = "";
  try { answer = await oneShot(text); } catch (e) { answer = quotaText(e); }
  const results = [{
    type: "article",
    id: "ans-" + Date.now(),
    title: answer.slice(0, 60),
    description: answer.slice(0, 120),
    input_message_content: { message_text: clean(answer).slice(0, 3900) },
  }];
  await tg("answerInlineQuery", { inline_query_id: q.id, results, cache_time: 0, is_personal: true });
}

export default async (req, context) => {
  if (req.method !== "POST") return new Response("ok", { status: 200 });
  if (SECRET && req.headers.get("x-telegram-bot-api-secret-token") !== SECRET) return new Response("no", { status: 401 });
  let update;
  try { update = await req.json(); } catch { return new Response("bad", { status: 400 }); }

  try {
    if (update.message || update.edited_message) await handleMessage(update.message || update.edited_message, context);
    else if (update.inline_query) await handleInline(update.inline_query);
  } catch (e) {}
  return new Response("ok", { status: 200 });
};
