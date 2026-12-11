import { reply, clearHistory, getUser, quotaText, generateImage, isImageRequest } from "./lib.mjs";

const KEY = process.env.WEB_CHAT_KEY;

export default async (req) => {
  const cors = { "access-control-allow-origin": "*", "access-control-allow-methods": "POST, OPTIONS", "access-control-allow-headers": "content-type", "access-control-max-age": "86400", "content-type": "application/json" };
  if (req.method === "OPTIONS") return new Response("", { status: 204, headers: cors });
  if (req.method !== "POST") return new Response(JSON.stringify({ error: "post only" }), { status: 405, headers: cors });
  let body;
  try { body = await req.json(); } catch { return new Response(JSON.stringify({ error: "bad json" }), { status: 400, headers: cors }); }
  if (!KEY || body.key !== KEY) return new Response(JSON.stringify({ error: "no" }), { status: 401, headers: cors });
  const text = String(body.message || "").trim();
  if (!text && !(body.image && body.image.data)) return new Response(JSON.stringify({ error: "empty" }), { status: 400, headers: cors });
  var image = null;
  if (body.image && body.image.data) {
    var data = String(body.image.data);
    var mime = String(body.image.mime || "image/jpeg");
    var m = /^data:([^;]+);base64,([\s\S]*)$/.exec(data);
    if (m) { mime = m[1]; data = m[2]; }
    if (data.length > 9000000) return new Response(JSON.stringify({ reply: "That image is too big. Try a smaller one." }), { status: 200, headers: cors });
    image = { mime: mime, data: data };
  }
  const userId = "web-owner", chatId = "web";
  const profile = await getUser(userId, chatId);
  if (/^\/(reset|clear)\b/i.test(text)) {
    await clearHistory(userId, chatId);
    return new Response(JSON.stringify({ reply: "Memory cleared." }), { status: 200, headers: cors });
  }
  if (!image && isImageRequest(text)) {
    const img = await generateImage(text, userId);
    if (img.data) return new Response(JSON.stringify({ reply: "Here is the image.", image: "data:" + img.mime + ";base64," + img.data, left: Math.max(0, img.cap - img.used) }), { status: 200, headers: cors });
    return new Response(JSON.stringify({ reply: img.message || "I could not make that image right now." }), { status: 200, headers: cors });
  }
  try {
    const answer = await reply(text, { userId, chatId, image: image });
    return new Response(JSON.stringify({ reply: answer }), { status: 200, headers: cors });
  } catch (e) {
    return new Response(JSON.stringify({ reply: quotaText(e), debug: String((e && e.message) || e).slice(0, 400), kind: e && e.kind }), { status: 200, headers: cors });
  }
};
