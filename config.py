"""
Python Bot Hosting Platform — Configuration
সব মান সরাসরি এই ফাইলে (env লাগবে না)
"""
import json
import os

# ==================== BOT ====================
BOT_TOKEN = "9077613586:AAG68C-MdH77zgOQE_xvHrnMauSP4T2gnJw"

# Main / Super Admin Telegram User IDs (full access)
ADMIN_IDS = [5858683864]

# ==================== CURRENCY ====================
CURRENCY = "৳"
MIN_DEPOSIT = 50
HOST_PRICE = 0

# Legacy static numbers (optional; dynamic methods Admin Panel থেকে add হয়)
BKASH_NUMBER = ""
NAGAD_NUMBER = ""
USDT_ADDRESS = ""

# ==================== HOSTING ====================
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOSTING_DIR = os.path.join(_BASE_DIR, "hosted_bots")
PENDING_DIR = os.path.join(_BASE_DIR, "pending_bots")
LOGS_DIR = os.path.join(_BASE_DIR, "bot_logs")
MAX_FILE_SIZE_MB = 25
MAX_RUNNING_BOTS = 0  # 0 = unlimited

# ==================== FIREBASE ====================
# Service account (optional — REST secret primarily used)
FIREBASE_CREDENTIALS = ""  # e.g. path to json file if you add one later
_DEFAULT_SA = {
    "type": "service_account",
    "project_id": "my-bot-7e427",
    "private_key_id": "40249db6463885e7ae24a359959e1f518d098ef6",
    "private_key": (
        "-----BEGIN PRIVATE KEY-----\n"
        "MIIEvAIBADANBgkqhkiG9w0BAQEFAASCBKYwggSiAgEAAoIBAQCvZjgK9RgIHdaj\n"
        "BDRkpHNFcRM8bIHnMGbduvp2nyACWHjVDYoCBI/wFOtW2NQNcMu6DLtFTRFnPCQg\n"
        "H1y0wjkekTKb8SOBSkFUaMwKyHBOqj7QE7Z86c1PpTI9X9M8LnWHo5shsNebA1iM\n"
        "NO4/rwA6yEszqV+GyBQ219fsFtokD0ry7oPC3hm7JnhSqz3l7lgr6lXYZ6wZ3Gd6\n"
        "9te+mRjmIDxbLF5bmO5UT7iGw/8dwjTA/u6D2Hn7evxJktIN98yXAImYI99PpEVY\n"
        "0rpvpDOEwwJhgOQOCKueh24FsEcQlXPPQH7/1e2370wpcFiE4Zrion1hNx6lDMVs\n"
        "g4Bw3+LpAgMBAAECggEAB346rS8oymn56idrFJSY7xHEVFu/VfDRqC3NduVX4PnG\n"
        "GbX1HB51RriiECj9sCBON8HE+1IuSOZ/FZc5Zuh4N7fUvWg5D9QsA87hTqGe+KFZ\n"
        "wxpgfKghUwJ36brPA55pe3SwEymioFbtgLnfJr3TaO93FPsqn0+rW2dvrECSq6Eg\n"
        "g5wwaKkXIijdYtAL8O/V6Bct4xOuueiEpXe0gjjcyyYGaPiVlpSSCxD0PdNGlGa/\n"
        "M7KmS2FiJuBs4E/3eF89TfG0MvZS5Sdf4whSCWQ3dtPi23o91Co2EyT1+4uoQGN8\n"
        "FQHN2vdIzvrdaOk82K5bp82EVopBu7Yfs/rtIUWNXQKBgQDWLJ4+u8fOk6FycAi2\n"
        "AYBuq+lnwjdjrcqex1zYezXUElLJWcUf9QgSMf14yk6QyH85VuIn1ngp6aDPTnu2\n"
        "AWtXDVmKY1caYDpgELVy24piJoi4r4QFL20cBzBw2RBNmsGO1zVxUIApOE/VnfFO\n"
        "9PIdAKqxHM9fsg4R2t9bnWo8nQKBgQDRpxeZmPl20L8O69pxrLgU5Lx4BLfDsYQk\n"
        "u+PhUwkE9TGLU/ifbD5H/npz93rED8kcPs7N2i/TU4UGZUkZgOfVgbJSa92VdW9s\n"
        "gJSZJMDizjp/4k2UyqAE9qLwPEVJq0A6DTLFvsZqVzEnnBn0Dyaqd1wdLvo/jtDx\n"
        "9whfDZi/vQKBgEPkevl5/1nN1MT5HNnNWhA7MM8ycuqHQg7ZNeZuEF88u7+WVHXP\n"
        "8BIMhMRQpV0iIapkj2Z/hzIKHG76+x50DrnWwoaq/QagcIDZaxuQ2qpIetjI0rnu\n"
        "EdFrugBb3t4q66bDM+7KzQXEExKtcbxMy59EAdgJQPed8vXYAywAl5fFAoGAYbQr\n"
        "LWu7JoIV6BBGVx+VEjefFZetREfgO3ZMtt+JnoPeOP5DKZi6VbbkvlKhJentYXpr\n"
        "ykdabnPH1LkzHe2THU86GWsnctWtvbUWi2Aze/98B8khOqxLcsS2HpsX90MVxXgN\n"
        "J1bHBRvpTnpTJghBjsPda8RO33vhKEJl5lZhz0kCgYBpaC6nSsqRn+G8FPky+hwU\n"
        "7LAP0Lc1vqJ+zGIQA6+38Tjij+lwKpz2TzNxrlAlbtnwgTo+k92WG+nKufQIqkGU\n"
        "1ckV14ZuYSKMlb8saIWgM+vrcl8GKhhvUjwo81eruNkzBk0aCbGQ3FbX2+5jg3dM\n"
        "Umd06PGlRZnRyoMetjMsIQ==\n"
        "-----END PRIVATE KEY-----\n"
    ),
    "client_email": "firebase-adminsdk-fbsvc@my-bot-7e427.iam.gserviceaccount.com",
    "client_id": "111879461588630117129",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/firebase-adminsdk-fbsvc%40my-bot-7e427.iam.gserviceaccount.com",
    "universe_domain": "googleapis.com",
}
FIREBASE_CREDENTIALS_JSON = json.dumps(_DEFAULT_SA)

# Realtime Database URL + legacy Database secret (working method)
FIREBASE_DB_URL = "https://my-bot-7e427-default-rtdb.firebaseio.com"
FIREBASE_DB_SECRET = "Lp0iYSfVM5PK9spSZfy0UQtny8yMLh6wBUNU9XpP"

# Firebase fail হলে local SQLite
USE_SQLITE_FALLBACK = True
SQLITE_PATH = os.path.join(_BASE_DIR, "hosting_bot.db")

# ==================== ADMIN PERMISSIONS ====================
PERMISSIONS = [
    "deposits",
    "plans",
    "bots",
    "users",
    "payments",
    "broadcast",
    "admins",
    "firebase",
    "support",
    "stats",
    "console",
]
DEFAULT_ADMIN_PERMISSIONS = [
    "deposits", "plans", "bots", "users", "payments", "support", "stats", "broadcast",
]
