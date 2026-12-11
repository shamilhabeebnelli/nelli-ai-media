import { dueReminders, dropReminder } from "./lib.mjs";

const TG = process.env.TELEGRAM_BOT_TOKEN;

async function tg(method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${TG}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({}));
}

export default async () => {
  if (!TG) return new Response("no token", { status: 200 });
  const due = await dueReminders(Date.now() + 5000);
  for (const r of due) {
    try {
      await tg("sendMessage", { chat_id: r.chat_id, text: "Reminder: " + String(r.task || "").slice(0, 900) });
      await dropReminder(r.key);
    } catch (e) {}
  }
  return new Response("checked " + due.length, { status: 200 });
};

export const config = { schedule: "* * * * *" };
