# nelli-ai-media

Uploader service for the Nelli AI Telegram bot. Fetches a URL and sends it to Telegram over MTProto (Py-Gram) up to 1.95 GiB.
Direct URLs with Content-Length stream with no disk; yt-dlp and unknown-length downloads use a per-user temp folder that is deleted after upload.
Secrets (TG_API_ID, TG_API_HASH, TG_BOT_TOKEN, MEDIA_SECRET) come from environment variables only.
