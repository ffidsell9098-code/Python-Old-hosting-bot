# 🤖 Telegram Bot Hosting Bot

পুরোনো স্টাইলের মতোই একটা সম্পূর্ণ **Bot Hosting Service**।

## ✨ Features

- ✅ ইউজার ফাইল আপলোড করতে পারবে (`.py` / `.zip`)
- ✅ Admin Approve / Reject সিস্টেম
- ✅ Approve হলে ফাইল automatically Hosted ফোল্ডারে চলে যাবে
- ✅ সুন্দর Button Menu (User + Admin)
- ✅ Admin Panel
- ✅ Console (Admin এর জন্য)
- ✅ Broadcast
- ✅ SQLite Database
- ✅ Pending / All Bots লিস্ট
- ✅ Real-time Admin Notification + Inline Approve/Reject Button

## 📦 Installation

```bash
# 1. Python 3.10+ লাগবে
pip install -r requirements.txt

# 2. bot_hosting_bot.py ফাইল খুলে নিচের জায়গায় আপনার তথ্য দিন:
BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"
ADMIN_IDS = [123456789, 987654321]   # আপনার Telegram User ID
```

## 🚀 Run

```bash
python bot_hosting_bot.py
```

## 👑 Admin Commands

| Command       | Description                  |
|---------------|------------------------------|
| /admin        | Admin Panel খুলবে            |
| /pending      | Pending bots দেখাবে          |
| /console      | System command চালানো        |
| Pending Bots  | Button থেকেও করা যায়         |
| All Bots      | সব বটের লিস্ট                |
| Stats         | সার্ভার স্ট্যাটাস            |
| Broadcast     | সব ইউজারকে মেসেজ             |

## 📤 User Flow

1. ইউজার **Upload Bot** চাপে
2. `.py` বা `.zip` ফাইল পাঠায়
3. বটের নাম দেয়
4. Request চলে যায় Admin এর কাছে
5. Admin **Approve** করলে → Hosted হয়ে যায়
6. ইউজারকে নোটিফিকেশন যায়

## 📁 Folder Structure

```
├── bot_hosting_bot.py
├── requirements.txt
├── hosting_bot.db          (auto create)
├── pending_bots/           (pending files)
└── hosted_bots/            (approved files)
```

## ⚠️ Important Notes

- এই বট শুধু **ফাইল Host** করে (Approve করে `hosted_bots` ফোল্ডারে রাখে)।
- আলাদা করে process manager (pm2 / systemd / screen) দিয়ে বট রান করতে হবে।
- Production এ ব্যবহারের আগে ভালো করে টেস্ট করুন।
- অজানা কোড রান করানো খুব বিপজ্জনক — সাবধানে ব্যবহার করুন।

## 🛠️ Customization

- `MAX_FILE_SIZE_MB` পরিবর্তন করতে পারেন
- চাইলে Auto Start feature যোগ করতে পারেন (subprocess দিয়ে)
- চাইলে Webhook mode এও চালাতে পারেন

---

Made with ❤️ for Bangla Telegram Community
