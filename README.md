# 🛡️ ShieldLearn — Anti-Piracy Telegram Lecture Mini App

Ek production-ready **Telegram Mini App + FastAPI Backend + Telegram Bot** jo lectures (videos & PDFs) ko unauthorized access, link sharing, forwarding aur casual piracy se bachane ke liye layered protection deta hai.

---

## 🔒 Isme kya-kya Anti-Piracy Features hain?

1. **Strict Telegram Auth (`HMAC-SHA256`):** Server har request se pehle `window.Telegram.WebApp.initData` signature aur `auth_date` verify karta hai. Fake `user_id` bhejkar login possible nahi hai.
2. **Single-Device Session Lock:** Agar ek student apna account kisi aur device/tab pe kholta hai, to purana playback session automatically revoke ho jata hai.
3. **Zero Raw Media URL Exposure:**
   - **HLS (`.m3u8`) / MP4 / PDF Proxy:** Backend har stream/segment/key URI ko rewrite karke signed, expiring proxy URLs (`/api/stream/{token}`) deta hai — browser Network tab me asli CDN link kabhi nahi dikhta.
   - **Bunny Stream Token Auth:** Optional signed embed URL (`SHA256(key + video_id + expires)`).
   - **Private Telegram Storage Channel:** `copyMessage` with `protect_content=True` — forward/save/copy Telegram ke andar disabled rehta hai.
4. **Dynamic Forensic Watermark:** Video ke upar student ka `Telegram ID`, `@username`, aur live timestamp randomly move hota rehta hai + faint diagonal anti-crop grid overlay.
5. **Tab-Switch / Focus Blur Shield:** App/tab switch karne ya window focus khone par video turant pause + blur ho jata hai aur event backend `audit_logs` me save ho jata hai.
6. **Custom Player (No Download Button):** Native download/PiP controls disabled + right-click, drag, copy aur DevTools/Save shortcuts blocked.
7. **Protected Private Channel Access:**
   - `getChatMember` membership check (cached with auto-invalidation).
   - **`creates_join_request=True`** invite links — Bot sirf active enrollment wale users ki join request approve karta hai, baaki auto-decline!
   - `/ban <user_id>` se leaker DB + Private Channel dono se turant ban ho jata hai.
8. **Admin Panel (Built-in):** Courses/Lectures add/delete, user access grant/revoke, ban/unban, one-time invite links, aur live piracy audit logs.

> **Honest Note:** Duniya ka koi bhi browser/WebView player bahar ke dusre phone camera ya hardware capture card ko 100% nahi rok sakta. Maximum enterprise-grade protection (Widevine/FairPlay hardware DRM) ke liye **Bunny Stream MediaCage DRM / VdoCipher** jaise DRM providers use kar sakte ho — ye project uska complete architecture & backend ready rakhta hai.

---

## 📁 Folder Structure

```text
telegram-lecture-miniapp/
├── app/
│   ├── config.py          # .env configuration
│   ├── database.py        # SQLite schema & queries
│   ├── security.py        # HMAC initData, session/playback tokens, Bunny URL signer
│   ├── telegram_api.py    # Bot API wrapper (getChatMember, copyMessage, invite links)
│   ├── bot_handlers.py    # /start, /myid, /grant, /revoke, /invite, /ban + join request handler
│   └── main.py            # FastAPI server, signed HLS/MP4/PDF proxy, Admin API, Webhook
├── frontend/
│   ├── index.html         # Mini App UI
│   ├── styles.css         # Mobile-first dark EdTech theme + watermark & blur shield
│   └── app.js             # Telegram SDK, HLS.js player, custom controls, Admin panel
├── tests/
│   └── test_smoke.py      # Security & API verification tests
├── bot_polling.py         # Optional local polling bot runner
├── requirements.txt
└── .env.example
```

---

## 🚀 Local Setup (Windows PowerShell)

```powershell
cd C:\Users\Welcome\.gemini\antigravity\scratch\telegram-lecture-miniapp

# 1. Install dependencies
pip install -r requirements.txt

# 2. Copy config file
copy .env.example .env

# 3. Run server (DEMO_MODE=true by default for browser preview!)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Browser me kholein: `http://localhost:8000` → **"Launch Demo Preview"** pe click karein.

---

## 🌐 Production Setup (Telegram ke andar live karne ke liye)

1. **Bot banao:** `@BotFather` → `/newbot` → `BOT_TOKEN` aur `BOT_USERNAME` `.env` me daalein.
2. **Apni Admin ID lo:** Local/live bot me `/myid` bhejein (ya `@userinfobot`) aur `ADMIN_IDS` me daalein.
3. **Strong Secret banao:**
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
   Isko `.env` ke `APP_SECRET` me daalein (aur `WEBHOOK_SECRET` ke liye bhi alag random string).
4. **Private Channels banao:**
   - **Members Channel (`REQUIRED_CHANNEL_ID`):** Private channel banao → **Restrict Saving Content** ON → Apne Bot ko **Admin** banao (*Invite Users via Link* permission ke saath).
   - **Storage Channel (`STORAGE_CHANNEL_ID`):** Ek alag private channel jisme sirf lectures/PDFs upload karoge → Bot ko Admin banao. Is channel ka link kisi ko mat dena!
   - Channel ID nikaalne ke liye channel se koi message `@RawDataBot` ya apne bot pe forward karein (format: `-100xxxxxxxxxx`).
5. **Deploy (HTTPS zaroori hai):** Render / Railway / Fly.io / VPS (Nginx + SSL) pe deploy karein.
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port 8000`
   - `.env` me **`DEMO_MODE=false`** aur `PUBLIC_APP_URL=https://your-domain.com` set karein.
6. **BotFather me Mini App connect karo:**
   - `@BotFather` → `/mybots` → Bot select → **Bot Settings → Menu Button → Configure menu button** → `https://your-domain.com` set karein.
7. **Webhook set karo** (ek baar browser ya PowerShell se call karein):
   ```powershell
   Invoke-RestMethod "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=https://your-domain.com/api/webhook/<WEBHOOK_SECRET>&secret_token=<WEBHOOK_SECRET>"
   ```
   *(Local testing bina HTTPS ke karni ho to alag terminal me `python bot_polling.py` chala sakte ho.)*

---

## 🛠️ Bot Admin Commands

| Command | Kaam |
| :--- | :--- |
| `/myid` | Apni Telegram ID dekhein |
| `/stats` | Users, batches, enrollments & 24h security alerts |
| `/grant <user_id> <course_id> [days]` | User ko batch access do |
| `/revoke <user_id> <course_id>` | Batch access hatao + session kill + channel kick |
| `/invite [course_id] [user_id]` | 24h Join-Request protected link generate karo |
| `/ban <user_id> [reason]` | Leaker ko DB + Private Channel dono se permanently ban karo |
| `/unban <user_id>` | Ban hatao |

---

## 🚂 One-Click Railway Deploy

1. Railway Dashboard → **New Project → Deploy from GitHub Repo** → select this repository.
2. Railway automatically detects [Dockerfile](Dockerfile) and [railway.json](railway.json) (`healthcheck: /api/health`).
3. **Settings → Variables** me ye Environment Variables add karein:
   - `BOT_TOKEN`
   - `BOT_USERNAME`
   - `TELEGRAM_API_ID` & `TELEGRAM_API_HASH` *(optional, from `my.telegram.org` — enables direct in-app streaming up to 2 GB!)*
   - `APP_SECRET` *(long random string)*
   - `WEBHOOK_SECRET` *(long random string)*
   - `ADMIN_IDS` *(comma-separated Telegram user IDs)*
   - `STORAGE_CHANNEL_ID` *(e.g. `-100xxxxxxxxxx`)*
   - `REQUIRED_CHANNEL_ID` *(optional)*
   - `ACCESS_MODE=hybrid`
   - `PUBLIC_APP_URL=https://<your-app>.up.railway.app`
   - `PLAYBACK_TOKEN_TTL_SECONDS=1800`
   - `DEMO_MODE=false`
4. *(Recommended)* **Settings → Volumes** me `/app/data` mount karein taaki SQLite DB aur MTProto session restarts par safe rahein.
5. **Webhook set karein** (ek baar PowerShell ya browser me):
   ```powershell
   Invoke-RestMethod "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=https://<your-app>.up.railway.app/api/webhook/<WEBHOOK_SECRET>&secret_token=<WEBHOOK_SECRET>&allowed_updates=%5B%22message%22%2C%22chat_join_request%22%2C%22chat_member%22%2C%22channel_post%22%2C%22edited_channel_post%22%5D"
   ```
6. `@BotFather` ya `setChatMenuButton` se Mini App URL `https://<your-app>.up.railway.app` set karein.

---

## ✅ Run Security Tests

```powershell
python tests/test_smoke.py
```
