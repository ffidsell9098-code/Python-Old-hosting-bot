# 🤖 Python Bot Hosting Platform

Firebase + SQLite backed Telegram bot hosting service।  
ইউজার `.py` / `.zip` আপলোড করে → plan validation → auto host & run।

## ✨ Features

| Feature | Detail |
|---------|--------|
| **Upload** | `.py` এবং `.zip` (nested project সহ) |
| **Plans** | মূল্য, duration, bot limit — Admin তৈরি করে |
| **Deposit** | bKash / Nagad / USDT → Admin approve |
| **Multi-Admin** | অন্য admin যোগ/রিমুভ + granular permission |
| **Firebase** | Realtime Database (fallback: SQLite) |
| **Process Manager** | Per-bot virtualenv, dependency install, Start / Stop / Logs / Auto-start on boot |
| **Support** | Ticket system |
| **Broadcast** | সব ইউজারকে মেসেজ |

### Admin permissions (custom access)

`deposits` · `plans` · `bots` · `users` · `broadcast` · `admins` · `firebase` · `support` · `stats` · `console`

Main admin (`ADMIN_IDS`) সবসময় full access পায়। অন্য admin কে শুধু দরকারি permission দিন।

## 📦 Install

```bash
pip install -r requirements.txt
config.py এ BOT_TOKEN / ADMIN_IDS / Firebase ইতিমধ্যে সেট আছে — প্রয়োজন হলে শুধু config.py এডিট করুন
```

### Firebase (optional কিন্তু recommended)

1. Firebase Console → Realtime Database তৈরি করুন  
2. Service account JSON ডাউনলোড  
3. Env:
   - `FIREBASE_DB_URL=https://xxx.firebaseio.com`
   - `FIREBASE_CREDENTIALS=/path/serviceAccount.json`  
     অথবা `FIREBASE_CREDENTIALS_JSON={...}`

Firebase না থাকলে `USE_SQLITE_FALLBACK=1` থাকলে local `hosting_bot.db` ব্যবহার হবে।

## 🚀 Run

```bash
python bot_hosting_bot.py
```

Railway / Render:
- `Procfile` / `railway.toml` আছে
- config.py তে সব hardcoded — env লাগবে না

## 👑 Admin

| Action | How |
|--------|-----|
| Panel | `/admin` |
| Add plan | Admin → Plan Management → Create |
| Approve deposit | Pending Deposits |
| Approve bot upload | Pending Bots → Approve & Start |
| Add another admin | Admin Management → Add Admin → permissions |
| Toggle access | Admin Management → Perms → tap to toggle |

## 👤 User flow

1. **Deposit** → TX submit → Admin approve → balance  
2. **Plans** → buy plan (balance কেটে যায়)  
3. **Upload Bot** → `.py` / `.zip` + name  
4. Admin **Approve & Start**  
5. **My Bots** → Start / Stop / Logs / Delete  

Plan expire হলে bots auto-stop; নতুন plan কিনলে auto-start।

## 📁 Structure

```
Bot_Hosting_Platform/
├── bot_hosting_bot.py   # main Telegram bot
├── config.py
├── database.py          # Firebase + SQLite
├── worker_manager.py    # process start/stop
├── requirements.txt
├── Procfile
├── railway.toml
├── .env.example
├── hosted_bots/         # approved bots
├── pending_bots/        # uploads waiting approval
└── bot_logs/            # per-bot logs
```

## ⚠️ Security notes

- Uploaded Python code server-এর permissions নিয়েই execute হয়; virtualenv dependency isolation দেয়, security sandbox নয়।
- Production-এ প্রতিটি customer bot Docker/container বা আলাদা OS user/VM-এ চালান এবং CPU/RAM/disk/network limits দিন।
- প্রতিটি bot-এর জন্য আলাদা virtualenv তৈরি হয়; common bot packages সেখানে install হয়। অতিরিক্ত/pinned package লাগলে project ZIP-এর root-এ `requirements.txt` দিন।
- `ADMIN_IDS` গোপন রাখুন; main admin ছাড়া `admins` permission সাবধানে দিন।

---

Made for Bangla Telegram community ❤️
