import { indexDocument } from "./lib.mjs";

const TG = process.env.TELEGRAM_BOT_TOKEN;
const SECRET = process.env.TELEGRAM_WEBHOOK_SECRET;

async function tg(method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${TG}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({}));
}

async function downloadFile(fileId, maxBytes) {
  const info = await tg("getFile", { file_id: fileId });
  const fp = info && info.result && info.result.file_path;
  if (!fp) return null;
  const r = await fetch("https://api.telegram.org/file/bot" + TG + "/" + fp);
  if (!r.ok) return null;
  const buf = Buffer.from(await r.arrayBuffer());
  if (buf.length > maxBytes) return { tooBig: true };
  return { data: buf.toString("base64") };
}

export default async (req) => {
  if (SECRET && req.headers.get("x-key") !== SECRET) return new Response("no", { status: 401 });
  let body = null;
  try { body = await req.json(); } catch (e) { return new Response("bad", { status: 400 }); }
  const chatId = String(body.chat_id || "");
  const userId = String(body.user_id || chatId);
  try {
    const got = await downloadFile(body.file_id, 19 * 1024 * 1024);
    if (!got || got.tooBig) {
      await tg("sendMessage", { chat_id: chatId, text: "I could not open that file. Telegram may not allow me to download it." });
      return new Response("ok", { status: 200 });
    }
    const r = await indexDocument(userId, body.name, body.mime, got.data);
    if (!r.ok) {
      await tg("sendMessage", { chat_id: chatId, text: r.message });
      return new Response("ok", { status: 200 });
    }
    await tg("sendMessage", {
      chat_id: chatId,
      text: "Indexed " + r.name + " (" + r.chunks + " pieces). Ask me anything from it." +
        (r.truncated ? " It was long, so I kept the first part." : ""),
    });
  } catch (e) {
    try { await tg("sendMessage", { chat_id: chatId, text: "Something went wrong reading that document. Try it again." }); } catch (e2) {}
  }
  return new Response("ok", { status: 200 });
};
