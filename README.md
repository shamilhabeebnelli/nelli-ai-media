# nelli-ai-media

Uploader service for the Nelli AI Telegram bot. Fetches a URL and sends it to Telegram over MTProto (Py-Gram) up to 1.95 GiB.
Direct URLs with Content-Length stream with no disk; yt-dlp and unknown-length downloads use a per-user temp folder that is deleted after upload.
Secrets (TG_API_ID, TG_API_HASH, TG_BOT_TOKEN, MEDIA_SECRET) come from environment variables only.

## netlify/ - the bot front end

The Telegram bot itself: a webhook, not a polling process. Telegram posts updates to `netlify/functions/telegram.mjs`, which answers through the Bot API.

- `functions/telegram.mjs` (408 lines) - the webhook. Routes messages, commands, groups and inline queries; handles photos, voice notes and documents; triggers the PDF and OCR tools.
- `functions/lib.mjs` (1,434 lines) - everything behind it: model calls (Groq, Cloudflare Workers AI, Gemini fallback), prompts and chat history, Netlify Blobs state, web search, transcription, voice replies, image generation and editing, saved notes, the document index (local BM25), reminders, and the client for the media service in this repo.
- `functions/indexdoc-background.mjs` (50 lines) - background job that indexes a document, using the media service for PDF text and OCR.
- `functions/remind.mjs` (24 lines) - runs every minute and sends due reminders.
- `functions/chat.mjs` (40 lines) - leftover from the dropped web surface, not used by the bot.
- `netlify.toml`, `package.json`, `public/index.html` - site config, dependencies and landing page.

Deploy: Netlify base directory `netlify`, functions directory `netlify/functions`, publish directory `public`.

### Environment variables (names only, values never in this repo)

| Variable | Used by | What it is |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | telegram, indexdoc, remind | bot token from BotFather |
| `TELEGRAM_WEBHOOK_SECRET` | every function | secret Telegram sends in the webhook header |
| `ALLOWED_USER_ID` | telegram | the Telegram user id allowed to use the bot |
| `GROQ_API_KEY` | lib | chat model |
| `GEMINI_API_KEY` | lib | fallback model |
| `CF_ACCOUNT_ID`, `CF_API_TOKEN` | lib | Cloudflare Workers AI (embeddings, Whisper, voice, images, vision) |
| `MEDIA_URL`, `MEDIA_SECRET` | lib, telegram | the media service in this repo (PDF tools, OCR, large uploads) |

The media service needs `TG_API_ID`, `TG_API_HASH`, `TG_BOT_TOKEN`, `MEDIA_SECRET` and optionally `JOB_DIR` and `MAX_BYTES`.
