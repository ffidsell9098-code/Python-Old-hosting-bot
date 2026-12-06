import os
import sys
import sqlite3
import logging
import shutil
import zipfile
import subprocess
import signal
import time
import threading
from datetime import datetime
from pathlib import Path

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
    ConversationHandler,
)

# ==================== CONFIG ====================
BOT_TOKEN = "9077613586:AAG68C-MdH77zgOQE_xvHrnMauSP4T2gnJw"
ADMIN_IDS = [5858683864]
HOSTING_DIR = "hosted_bots"
PENDING_DIR = "pending_bots"
LOGS_DIR = "bot_logs"
DB_NAME = "hosting_bot.db"
MAX_FILE_SIZE_MB = 20

# Conversation states
UPLOAD_FILE, WAITING_BOT_NAME = range(2)

# Running processes memory
running_processes = {}  # bot_id: subprocess.Popen

# ==================== LOGGING ====================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(sys.stdout),  # Live console on Railway
    ]
)
logger = logging.getLogger(__name__)

# ==================== DATABASE ====================
def init_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT,
            joined_at TEXT
        )
    """)
    
    c.execute("""
        CREATE TABLE IF NOT EXISTS bots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            bot_name TEXT,
            original_filename TEXT,
            file_path TEXT,
            status TEXT DEFAULT 'pending',
            uploaded_at TEXT,
            approved_at TEXT,
            approved_by INTEGER,
            pid INTEGER,
            notes TEXT
        )
    """)
    
    c.execute("""
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER,
            action TEXT,
            details TEXT,
            created_at TEXT
        )
    """)
    
    conn.commit()
    conn.close()

def add_user(user_id, username, full_name):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute(
        "INSERT OR IGNORE INTO users (user_id, username, full_name, joined_at) VALUES (?, ?, ?, ?)",
        (user_id, username, full_name, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()

def add_bot(user_id, bot_name, original_filename, file_path):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute(
        """INSERT INTO bots (user_id, bot_name, original_filename, file_path, status, uploaded_at)
           VALUES (?, ?, ?, ?, 'pending', ?)""",
        (user_id, bot_name, original_filename, file_path, datetime.now().isoformat())
    )
    bot_id = c.lastrowid
    conn.commit()
    conn.close()
    return bot_id

def get_pending_bots():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        SELECT b.id, b.user_id, u.username, u.full_name, b.bot_name, b.original_filename, b.uploaded_at
        FROM bots b
        LEFT JOIN users u ON b.user_id = u.user_id
        WHERE b.status = 'pending'
        ORDER BY b.uploaded_at ASC
    """)
    rows = c.fetchall()
    conn.close()
    return rows

def get_user_bots(user_id):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        SELECT id, bot_name, status, uploaded_at, approved_at, pid
        FROM bots WHERE user_id = ?
        ORDER BY uploaded_at DESC
    """, (user_id,))
    rows = c.fetchall()
    conn.close()
    return rows

def get_bot_by_id(bot_id):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT * FROM bots WHERE id = ?", (bot_id,))
    row = c.fetchone()
    conn.close()
    return row

def update_bot_status(bot_id, status, approved_by=None, notes=None, pid=None, file_path=None):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    if file_path:
        c.execute("UPDATE bots SET file_path=? WHERE id=?", (file_path, bot_id))
    
    if status in ["approved", "running"]:
        c.execute(
            """UPDATE bots SET status=?, approved_at=COALESCE(approved_at, ?), approved_by=COALESCE(approved_by, ?), notes=?, pid=? WHERE id=?""",
            (status, datetime.now().isoformat(), approved_by, notes, pid, bot_id)
        )
    else:
        c.execute(
            """UPDATE bots SET status=?, notes=?, pid=? WHERE id=?""",
            (status, notes, pid, bot_id)
        )
    conn.commit()
    conn.close()


def log_action(admin_id, action, details):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute(
        "INSERT INTO logs (admin_id, action, details, created_at) VALUES (?, ?, ?, ?)",
        (admin_id, action, details, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()

def get_all_bots():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        SELECT b.id, b.user_id, u.username, b.bot_name, b.status, b.uploaded_at, b.pid
        FROM bots b
        LEFT JOIN users u ON b.user_id = u.user_id
        ORDER BY b.uploaded_at DESC
    """)
    rows = c.fetchall()
    conn.close()
    return rows

def get_stats():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users")
    total_users = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM bots")
    total_bots = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM bots WHERE status='pending'")
    pending = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM bots WHERE status IN ('approved', 'running', 'stopped')")
    approved = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM bots WHERE status='running'")
    running = c.fetchone()[0]
    conn.close()
    return total_users, total_bots, pending, approved, running

# ==================== PROCESS MANAGEMENT ====================
def ensure_dirs():
    Path(HOSTING_DIR).mkdir(exist_ok=True)
    Path(PENDING_DIR).mkdir(exist_ok=True)
    Path(LOGS_DIR).mkdir(exist_ok=True)

def find_main_py(folder_path):
    """Find the main python file to run. Returns relative filename only.
    Strongly prefers root-level files over nested ones.
    """
    folder = Path(folder_path).resolve()
    
    if not folder.exists():
        logger.error(f"Folder does not exist: {folder}")
        return None
    
    all_files = [str(f.relative_to(folder)) for f in folder.rglob("*") if f.is_file()]
    logger.info(f"Files in {folder}: {all_files}")
    
    # 1. Priority names in ROOT only
    candidates = [
        "main.py", "bot.py", "app.py", "host_bot.py", "__main__.py",
        "run.py", "start.py", "server.py", "index.py", "bot_main.py",
        "worker_manager.py", "manager.py"
    ]
    
    for name in candidates:
        if (folder / name).is_file():
            logger.info(f"Found priority ROOT file: {name}")
            return name
    
    # 2. Any .py file directly in root
    root_py = sorted([f.name for f in folder.glob("*.py") if f.is_file()], key=len)
    if root_py:
        logger.info(f"Found root py file: {root_py[0]}")
        return root_py[0]
    
    # 3. Look one level deep only (common when zip has a single folder)
    for sub in folder.iterdir():
        if sub.is_dir() and not sub.name.startswith("."):
            for name in candidates:
                if (sub / name).is_file():
                    rel = f"{sub.name}/{name}"
                    logger.info(f"Found priority file in subfolder: {rel}")
                    return rel
            sub_py = sorted([f.name for f in sub.glob("*.py") if f.is_file()], key=len)
            if sub_py:
                rel = f"{sub.name}/{sub_py[0]}"
                logger.info(f"Found py file in subfolder: {rel}")
                return rel

    
    # Search recursively (return relative path)
    py_files = list(folder.rglob("*.py"))
    if py_files:
        rel = py_files[0].relative_to(folder)
        logger.info(f"Found nested py file: {rel}")
        return str(rel)
    
    return None

def extract_if_zip(folder_path, original_filename):
    """If zip, extract it"""
    folder = Path(folder_path)
    zip_path = folder / original_filename
    
    if original_filename.lower().endswith(".zip") and zip_path.exists():
        try:
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(folder)
            zip_path.unlink(missing_ok=True)
            logger.info(f"Extracted zip: {original_filename} into {folder}")
            return True
        except Exception as e:
            logger.error(f"Failed to extract zip: {e}")
            return False
    return True

def is_package_installed(package_name):
    """Quick check if a package is already installed"""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "show", package_name],
            capture_output=True, text=True, timeout=8
        )
        return result.returncode == 0
    except:
        return False


def install_requirements(folder_path, log_handle):
    """Smart install: only install missing packages + requirements.txt"""
    folder = Path(folder_path)
    req_file = folder / "requirements.txt"
    
    # Only important packages (root requirements.txt already has most)
    important_packages = [
        "aiohttp", "requests", "httpx", "python-telegram-bot", "pyrogram",
        "telethon", "tgcrypto", "python-dotenv", "pillow", "firebase-admin",
        "motor", "pymongo", "apscheduler", "pytz", "aiofiles", "cryptography",
        "pyTelegramBotAPI",  # provides: import telebot
    ]
    
    missing = []
    for pkg in important_packages:
        clean_name = pkg.split("[")[0].split("==")[0].strip()
        if not is_package_installed(clean_name):
            missing.append(pkg)
    
    if missing:
        try:
            log_handle.write(f"📦 Installing missing: {', '.join(missing)}\n")
            log_handle.flush()
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"] + missing,
                cwd=folder_path,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                timeout=180
            )
            log_handle.write("✅ Missing packages installed\n")
            log_handle.flush()
        except Exception as e:
            log_handle.write(f"⚠️ Package install warning: {e}\n")
            log_handle.flush()
    else:
        log_handle.write("✅ All packages already present (fast start)\n")
        log_handle.flush()
    
    # requirements.txt if present
    if req_file.exists():
        try:
            log_handle.write("📦 Found requirements.txt → Installing...\n")
            log_handle.flush()
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", "requirements.txt", "--quiet", "--disable-pip-version-check"],
                cwd=folder_path,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                timeout=180
            )
            if result.returncode == 0:
                log_handle.write("✅ requirements.txt installed\n")
            else:
                log_handle.write("⚠️ Some packages from requirements.txt may have failed\n")
            log_handle.flush()
        except Exception as e:
            log_handle.write(f"❌ requirements install error: {e}\n")
            log_handle.flush()
    
    return sys.executable



def start_bot_process(bot_id, folder_path, original_filename):
    """Start a bot process and return PID"""
    global running_processes
    
    folder_path = str(Path(folder_path).resolve())
    logger.info(f"Starting bot {bot_id} from folder: {folder_path}")
    
    # Extract if needed
    extract_if_zip(folder_path, original_filename)
    
    main_file = find_main_py(folder_path)
    if not main_file:
        logger.error(f"No .py file found for bot {bot_id} in {folder_path}")
        return None, "No Python file found inside the folder"
    
    log_file = os.path.join(LOGS_DIR, f"bot_{bot_id}.log")
    
    try:
        log_handle = open(log_file, "a", encoding="utf-8")
        log_handle.write(f"\n\n===== STARTED at {datetime.now()} =====\n")
        log_handle.write(f"Folder: {folder_path}\n")
        log_handle.write(f"Main file: {main_file}\n")
        log_handle.flush()
        
        # Install all needed packages
        python_exec = install_requirements(folder_path, log_handle)
        
        log_handle.write(f"Command: {python_exec} {main_file}\n")
        log_handle.write("-" * 50 + "\n")
        log_handle.flush()
        
        # Start process
        process = subprocess.Popen(
            [python_exec, main_file],
            cwd=folder_path,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        
        running_processes[bot_id] = {
            "process": process,
            "log_handle": log_handle,
            "started_at": datetime.now().isoformat()
        }
        
        logger.info(f"✅ Bot {bot_id} started | PID={process.pid} | cwd={folder_path} | file={main_file}")
        return process.pid, None
        
    except Exception as e:
        logger.error(f"Failed to start bot {bot_id}: {e}")
        return None, str(e)

def stop_bot_process(bot_id):
    """Stop a running bot"""
    global running_processes
    
    bot = get_bot_by_id(bot_id)
    if not bot:
        return False, "Bot not found"
    
    pid = bot[9]  # pid column
    
    # Try from memory first
    if bot_id in running_processes:
        try:
            proc_info = running_processes[bot_id]
            process = proc_info["process"]
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            
            if proc_info.get("log_handle"):
                proc_info["log_handle"].close()
            
            del running_processes[bot_id]
            logger.info(f"🛑 Bot {bot_id} stopped (from memory)")
            return True, None
        except Exception as e:
            logger.error(f"Error stopping from memory: {e}")
    
    # Try by PID
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(1)
            try:
                os.kill(pid, 0)  # Check if still alive
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            logger.info(f"🛑 Bot {bot_id} stopped (PID {pid})")
            return True, None
        except ProcessLookupError:
            return True, "Process already dead"
        except Exception as e:
            return False, str(e)
    
    return False, "No PID found"


def delete_bot_completely(bot_id):
    """Stop process + delete files + remove from database"""
    bot = get_bot_by_id(bot_id)
    if not bot:
        return False, "Bot not found"
    
    # 1. Stop if running
    try:
        stop_bot_process(bot_id)
    except:
        pass
    
    # 2. Delete files
    folder = bot[4]
    try:
        if folder and os.path.exists(folder):
            shutil.rmtree(folder, ignore_errors=True)
            logger.info(f"Deleted folder: {folder}")
    except Exception as e:
        logger.error(f"Error deleting folder: {e}")
    
    # 3. Delete log
    log_file = os.path.join(LOGS_DIR, f"bot_{bot_id}.log")
    try:
        if os.path.exists(log_file):
            os.remove(log_file)
    except:
        pass
    
    # 4. Remove from DB
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("DELETE FROM bots WHERE id = ?", (bot_id,))
        conn.commit()
        conn.close()
        logger.info(f"🗑️ Bot {bot_id} completely deleted from database")
        return True, None
    except Exception as e:
        return False, str(e)


def get_bot_log(bot_id, lines=40):
    """Get last N lines of bot log"""
    log_file = os.path.join(LOGS_DIR, f"bot_{bot_id}.log")
    if not os.path.exists(log_file):
        return "No log file found yet."
    
    try:
        with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
            all_lines = f.readlines()
            last_lines = all_lines[-lines:]
            return "".join(last_lines) if last_lines else "Log is empty."
    except Exception as e:
        return f"Error reading log: {e}"

def is_process_running(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False

# ==================== HELPERS ====================
def is_admin(user_id):
    return user_id in ADMIN_IDS

def main_menu_keyboard(user_id):
    keyboard = [
        [KeyboardButton("📤 Upload Bot"), KeyboardButton("📂 My Bots")],
        [KeyboardButton("📊 Status"), KeyboardButton("ℹ️ Help")],
    ]
    if is_admin(user_id):
        keyboard.append([KeyboardButton("🛠 Admin Panel")])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def admin_menu_keyboard():
    keyboard = [
        [KeyboardButton("⏳ Pending Bots"), KeyboardButton("📋 All Bots")],
        [KeyboardButton("📊 Stats"), KeyboardButton("🖥 Live Console")],
        [KeyboardButton("📢 Broadcast"), KeyboardButton("🔙 Main Menu")],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

# ==================== USER HANDLERS ====================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    add_user(user.id, user.username, user.full_name)
    
    text = (
        f"👋 হ্যালো **{user.first_name}**!\n\n"
        "আমি একটি **Bot Hosting Service**।\n"
        "আপনি এখানে আপনার Telegram Bot ফাইল আপলোড করতে পারেন।\n\n"
        "📌 **কিভাবে কাজ করে:**\n"
        "1️⃣ ফাইল আপলোড করুন (`.py` বা `.zip`)\n"
        "2️⃣ Admin Approve করবে\n"
        "3️⃣ Approve হলে বট **অটোমেটিক Start** হয়ে যাবে\n\n"
        "নিচের মেনু থেকে অপশন বেছে নিন 👇"
    )
    await update.message.reply_text(
        text,
        parse_mode="Markdown",
        reply_markup=main_menu_keyboard(user.id)
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 **Help / সাহায্য**\n\n"
        "• **Upload Bot** → `.py` বা `.zip` ফাইল আপলোড করুন\n"
        "• **My Bots** → আপনার সব বটের স্ট্যাটাস\n"
        "• **Status** → সার্ভার স্ট্যাটাস\n\n"
        "⚠️ **নিয়ম:**\n"
        "- শুধুমাত্র `.py` এবং `.zip` ফাইল\n"
        "- সর্বোচ্চ সাইজ: 20 MB\n"
        "- Admin Approve এর পর বট অটো Start হবে\n"
        "- অশ্লীল / হ্যাকিং বট আপলোড করবেন না\n"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    total_users, total_bots, pending, approved, running = get_stats()
    text = (
        "📊 **Server Status**\n\n"
        f"👥 Total Users: `{total_users}`\n"
        f"🤖 Total Bots: `{total_bots}`\n"
        f"⏳ Pending: `{pending}`\n"
        f"✅ Approved: `{approved}`\n"
        f"🟢 Running: `{running}`\n\n"
        f"🕒 `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def my_bots(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    bots = get_user_bots(user_id)
    
    if not bots:
        await update.message.reply_text(
            "📂 আপনার কোনো বট নেই।\n\n**Upload Bot** বাটনে ক্লিক করে ফাইল আপলোড করুন।",
            parse_mode="Markdown"
        )
        return
    
    text = "📂 **আপনার Bots:**\n\n"
    for bot in bots:
        bot_id, name, status, uploaded, approved, pid = bot
        
        # Live check
        if status == "running" and not is_process_running(pid):
            status = "stopped"
            update_bot_status(bot_id, "stopped", pid=None)
        
        status_emoji = {
            "pending": "⏳",
            "approved": "✅",
            "rejected": "❌",
            "running": "🟢",
            "stopped": "🔴"
        }.get(status, "❓")
        
        text += (
            f"{status_emoji} **{name}** (ID: `{bot_id}`)\n"
            f"   Status: `{status}`\n"
            f"   Uploaded: `{uploaded[:16] if uploaded else 'N/A'}`\n"
        )
        if pid:
            text += f"   PID: `{pid}`\n"
        text += "\n"
    
    await update.message.reply_text(text, parse_mode="Markdown")

# ==================== UPLOAD FLOW ====================
async def upload_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📤 **Bot Upload**\n\n"
        "আপনার বটের ফাইল পাঠান (`.py` অথবা `.zip`)\n\n"
        "⚠️ সর্বোচ্চ সাইজ: 20 MB\n"
        "বাতিল করতে /cancel লিখুন।",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove()
    )
    return UPLOAD_FILE

async def receive_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    document = update.message.document
    
    if not document:
        await update.message.reply_text("❌ কোনো ফাইল পাওয়া যায়নি। আবার চেষ্টা করুন।")
        return UPLOAD_FILE
    
    file_name = document.file_name or "unknown"
    file_size = document.file_size or 0
    
    if not (file_name.lower().endswith(".py") or file_name.lower().endswith(".zip")):
        await update.message.reply_text(
            "❌ শুধুমাত্র `.py` এবং `.zip` ফাইল গ্রহণযোগ্য।"
        )
        return UPLOAD_FILE
    
    if file_size > MAX_FILE_SIZE_MB * 1024 * 1024:
        await update.message.reply_text(f"❌ ফাইল খুব বড়! সর্বোচ্চ {MAX_FILE_SIZE_MB} MB।")
        return UPLOAD_FILE
    
    context.user_data["temp_file_id"] = document.file_id
    context.user_data["temp_file_name"] = file_name
    context.user_data["temp_file_size"] = file_size
    
    await update.message.reply_text(
        f"✅ ফাইল পাওয়া গেছে: `{file_name}`\n\n"
        "এখন আপনার বটের একটি **নাম** দিন:",
        parse_mode="Markdown"
    )
    return WAITING_BOT_NAME

async def receive_bot_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bot_name = update.message.text.strip()
    
    if len(bot_name) < 3 or len(bot_name) > 40:
        await update.message.reply_text("❌ নাম ৩ থেকে ৪০ অক্ষরের মধ্যে হতে হবে।")
        return WAITING_BOT_NAME
    
    file_id = context.user_data["temp_file_id"]
    original_name = context.user_data["temp_file_name"]
    
    ensure_dirs()
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = "".join(c for c in bot_name if c.isalnum() or c in (" ", "-", "_")).strip()
    folder_name = f"{update.effective_user.id}_{timestamp}_{safe_name}"
    pending_path = os.path.join(PENDING_DIR, folder_name)
    os.makedirs(pending_path, exist_ok=True)
    
    file_path = os.path.join(pending_path, original_name)
    
    file = await context.bot.get_file(file_id)
    await file.download_to_drive(file_path)
    
    bot_id = add_bot(
        user_id=update.effective_user.id,
        bot_name=bot_name,
        original_filename=original_name,
        file_path=pending_path
    )
    
    await update.message.reply_text(
        f"✅ **আপলোড সফল!**\n\n"
        f"🤖 Bot Name: `{bot_name}`\n"
        f"📁 File: `{original_name}`\n"
        f"🆔 Request ID: `{bot_id}`\n\n"
        "⏳ এখন **Admin Approve** এর জন্য অপেক্ষা করুন।\n"
        "Approve হলে বট অটোমেটিক Start হয়ে যাবে।",
        parse_mode="Markdown",
        reply_markup=main_menu_keyboard(update.effective_user.id)
    )
    
    # Notify admins
    user = update.effective_user
    for admin_id in ADMIN_IDS:
        try:
            keyboard = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Approve & Start", callback_data=f"approve_{bot_id}"),
                    InlineKeyboardButton("❌ Reject", callback_data=f"reject_{bot_id}")
                ]
            ])
            await context.bot.send_message(
                chat_id=admin_id,
                text=(
                    f"🔔 **নতুন Bot Upload Request**\n\n"
                    f"👤 User: {user.full_name} (@{user.username or 'N/A'})\n"
                    f"🆔 User ID: `{user.id}`\n"
                    f"🤖 Bot Name: `{bot_name}`\n"
                    f"📁 File: `{original_name}`\n"
                    f"📦 Size: `{context.user_data['temp_file_size'] / 1024:.1f} KB`\n"
                    f"🆔 Request ID: `{bot_id}`"
                ),
                parse_mode="Markdown",
                reply_markup=keyboard
            )
        except Exception as e:
            logger.error(f"Failed to notify admin {admin_id}: {e}")
    
    context.user_data.clear()
    return ConversationHandler.END

async def cancel_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "❌ আপলোড বাতিল করা হয়েছে।",
        reply_markup=main_menu_keyboard(update.effective_user.id)
    )
    return ConversationHandler.END

# ==================== ADMIN HANDLERS ====================
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ আপনি Admin নন।")
        return
    
    await update.message.reply_text(
        "🛠 **Admin Panel**\n\nনিচের অপশন থেকে বেছে নিন:",
        parse_mode="Markdown",
        reply_markup=admin_menu_keyboard()
    )

async def pending_bots(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    pending = get_pending_bots()
    
    if not pending:
        await update.message.reply_text("✅ কোনো Pending Bot নেই।")
        return
    
    text = f"⏳ **Pending Bots** ({len(pending)}টি)\n\n"
    
    for bot in pending:
        bot_id, user_id, username, full_name, bot_name, filename, uploaded = bot
        text += (
            f"🆔 `{bot_id}` | 🤖 **{bot_name}**\n"
            f"   👤 {full_name} (@{username or 'N/A'})\n"
            f"   📁 `{filename}`\n"
            f"   🕒 {uploaded[:16]}\n\n"
        )
    
    keyboard = []
    for bot in pending[:8]:
        bot_id = bot[0]
        keyboard.append([
            InlineKeyboardButton(f"✅ {bot[4][:18]}", callback_data=f"approve_{bot_id}"),
            InlineKeyboardButton("❌", callback_data=f"reject_{bot_id}")
        ])
    
    await update.message.reply_text(
        text,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None
    )

async def all_bots(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    """Show all bots with pagination (6 bots per page)"""
    if not is_admin(update.effective_user.id):
        return
    
    bots = get_all_bots()
    
    if not bots:
        msg = "কোনো বট নেই।"
        if update.callback_query:
            await update.callback_query.edit_message_text(msg)
        else:
            await update.message.reply_text(msg)
        return
    
    PER_PAGE = 6
    total = len(bots)
    total_pages = (total + PER_PAGE - 1) // PER_PAGE
    page = max(0, min(page, total_pages - 1))
    
    start = page * PER_PAGE
    end = start + PER_PAGE
    page_bots = bots[start:end]
    
    text = f"📋 **All Bots** (Total: {total}) — Page {page+1}/{total_pages}\n\n"
    keyboard = []
    
    for bot in page_bots:
        bot_id, user_id, username, bot_name, status, uploaded, pid = bot
        
        # Live status check
        if status == "running" and not is_process_running(pid):
            status = "stopped"
            update_bot_status(bot_id, "stopped", pid=None)
        
        emoji = {"pending": "⏳", "approved": "✅", "rejected": "❌", "running": "🟢", "stopped": "🔴"}.get(status, "❓")
        safe_name = (bot_name or "Unknown")[:16]
        text += f"{emoji} `{bot_id}` | {safe_name} | `{status}`\n"
        
        row = []
        if status == "running":
            row.append(InlineKeyboardButton(f"⏹{bot_id}", callback_data=f"stop_{bot_id}"))
        elif status in ["stopped", "approved", "pending"]:
            row.append(InlineKeyboardButton(f"▶️{bot_id}", callback_data=f"start_{bot_id}"))
        
        row.append(InlineKeyboardButton("📜", callback_data=f"log_{bot_id}"))
        row.append(InlineKeyboardButton("🗑", callback_data=f"delete_{bot_id}"))
        keyboard.append(row)
    
    # Pagination buttons
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"bots_page_{page-1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"bots_page_{page+1}"))
    if nav:
        keyboard.append(nav)
    
    text += "\n▶️ Start | ⏹ Stop | 📜 Log | 🗑 Delete"
    
    markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    
    try:
        if update.callback_query:
            await update.callback_query.edit_message_text(
                text, parse_mode="Markdown", reply_markup=markup
            )
        else:
            await update.message.reply_text(
                text, parse_mode="Markdown", reply_markup=markup
            )
    except Exception as e:
        logger.error(f"all_bots error: {e}")
        # Fallback without markdown
        plain = text.replace("**", "").replace("`", "")
        if update.callback_query:
            await update.callback_query.edit_message_text(plain, reply_markup=markup)
        else:
            await update.message.reply_text(plain, reply_markup=markup)


async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    total_users, total_bots, pending, approved, running = get_stats()
    text = (
        "📊 **Admin Stats**\n\n"
        f"👥 Users: `{total_users}`\n"
        f"🤖 Total Bots: `{total_bots}`\n"
        f"⏳ Pending: `{pending}`\n"
        f"✅ Approved: `{approved}`\n"
        f"🟢 Currently Running: `{running}`\n"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def live_console(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    text = (
        "🖥 **Live Console**\n\n"
        "কোনো বটের লাইভ লগ দেখতে **All Bots** থেকে 📜 Log বাটনে ক্লিক করুন।\n\n"
        "অথবা কমান্ড ব্যবহার করুন:\n"
        "`/log <bot_id>`\n\n"
        "উদাহরণ: `/log 3`\n\n"
        "Railway Dashboard → Deployments → View Logs এও সম্পূর্ণ লাইভ লগ দেখতে পারবেন।"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def log_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    if not context.args:
        await update.message.reply_text("Usage: `/log <bot_id>`\nExample: `/log 3`", parse_mode="Markdown")
        return
    
    try:
        bot_id = int(context.args[0])
    except:
        await update.message.reply_text("❌ Invalid bot ID")
        return
    
    bot = get_bot_by_id(bot_id)
    if not bot:
        await update.message.reply_text("❌ Bot not found")
        return
    
    log_content = get_bot_log(bot_id, lines=50)
    
    if len(log_content) > 3500:
        log_content = log_content[-3500:]
    
    await update.message.reply_text(
        f"📜 **Log of Bot #{bot_id}** (`{bot[2]}`)\n\n```\n{log_content}\n```",
        parse_mode="Markdown"
    )

async def console_run(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    if not context.args:
        await update.message.reply_text("Usage: `/console <command>`", parse_mode="Markdown")
        return
    
    cmd = " ".join(context.args)
    
    dangerous = ["rm -rf", "mkfs", "dd if=", ":(){", "shutdown", "reboot", "halt", "mkfs."]
    if any(d in cmd.lower() for d in dangerous):
        await update.message.reply_text("⛔ Dangerous command blocked.")
        return
    
    try:
        result = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=15
        )
        output = result.stdout + result.stderr
        if not output:
            output = "(no output)"
        if len(output) > 3500:
            output = output[:3500] + "\n... (truncated)"
        
        await update.message.reply_text(
            f"🖥 **Console Output:**\n```\n{output}\n```",
            parse_mode="Markdown"
        )
        log_action(update.effective_user.id, "console", cmd)
    except subprocess.TimeoutExpired:
        await update.message.reply_text("⏰ Command timed out (15s).")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: `{e}`", parse_mode="Markdown")

async def broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    
    await update.message.reply_text(
        "📢 **Broadcast**\n\nযে মেসেজটি সব ইউজারকে পাঠাতে চান সেটি লিখুন:\n(বাতিল করতে /cancel)"
    )
    context.user_data["broadcast"] = True

async def handle_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("broadcast"):
        return
    
    if not is_admin(update.effective_user.id):
        return
    
    message = update.message.text
    context.user_data["broadcast"] = False
    
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT user_id FROM users")
    users = c.fetchall()
    conn.close()
    
    success = 0
    fail = 0
    for (uid,) in users:
        try:
            await context.bot.send_message(chat_id=uid, text=f"📢 **Broadcast**\n\n{message}", parse_mode="Markdown")
            success += 1
        except:
            fail += 1
    
    await update.message.reply_text(
        f"✅ Broadcast সম্পন্ন!\n\nসফল: {success}\nব্যর্থ: {fail}",
        reply_markup=admin_menu_keyboard()
    )
    log_action(update.effective_user.id, "broadcast", f"sent to {success} users")

# ==================== CALLBACK HANDLERS ====================
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    data = query.data
    admin_id = query.from_user.id
    
    if not is_admin(admin_id):
        await query.edit_message_text("⛔ আপনি Admin নন।")
        return
    
    # ========== APPROVE ==========
    if data.startswith("approve_"):
        bot_id = int(data.split("_")[1])
        bot = get_bot_by_id(bot_id)
        
        if not bot:
            await query.edit_message_text("❌ Bot পাওয়া যায়নি।")
            return
        
        if bot[5] != "pending":
            await query.edit_message_text(f"⚠️ এই বটটি ইতিমধ্যে `{bot[5]}` স্ট্যাটাসে আছে।")
            return
        
        src = bot[4]
        dest = os.path.join(HOSTING_DIR, os.path.basename(src))
        
        try:
            if os.path.exists(src):
                shutil.move(src, dest)
                logger.info(f"Moved bot {bot_id} from {src} → {dest}")
            
            # Start the bot
            pid, error = start_bot_process(bot_id, dest, bot[3])
            
            if pid:
                update_bot_status(bot_id, "running", approved_by=admin_id, notes="Approved & Started", pid=pid, file_path=dest)
                status_msg = f"✅ **Approved & Started!**\nPID: `{pid}`"
            else:
                update_bot_status(bot_id, "approved", approved_by=admin_id, notes=f"Approved but failed to start: {error}", pid=None, file_path=dest)
                status_msg = f"✅ Approved but **failed to start**\nError: `{error}`"
            
            # Notify user
            try:
                await context.bot.send_message(
                    chat_id=bot[1],
                    text=(
                        f"🎉 **আপনার বট Approve হয়েছে!**\n\n"
                        f"🤖 Bot: `{bot[2]}`\n"
                        f"🆔 ID: `{bot_id}`\n"
                        f"{'🟢 বট এখন Running অবস্থায় আছে!' if pid else '⚠️ Approve হয়েছে কিন্তু Start করতে সমস্যা হয়েছে।'}"
                    ),
                    parse_mode="Markdown"
                )
            except:
                pass
            
            await query.edit_message_text(
                f"{status_msg}\n\n🤖 **{bot[2]}** (ID: `{bot_id}`)"
            )
            log_action(admin_id, "approve", f"bot_id={bot_id}, pid={pid}")
            
        except Exception as e:
            await query.edit_message_text(f"❌ Error: {e}")
    
    # ========== REJECT ==========
    elif data.startswith("reject_"):
        bot_id = int(data.split("_")[1])
        bot = get_bot_by_id(bot_id)
        
        if not bot:
            await query.edit_message_text("❌ Bot পাওয়া যায়নি।")
            return
        
        if bot[5] != "pending":
            await query.edit_message_text(f"⚠️ এই বটটি ইতিমধ্যে `{bot[5]}` স্ট্যাটাসে আছে।")
            return
        
        try:
            if os.path.exists(bot[4]):
                shutil.rmtree(bot[4])
        except:
            pass
        
        update_bot_status(bot_id, "rejected", approved_by=admin_id, notes="Rejected")
        
        try:
            await context.bot.send_message(
                chat_id=bot[1],
                text=(
                    f"❌ **আপনার বট Reject করা হয়েছে।**\n\n"
                    f"🤖 Bot: `{bot[2]}`\n"
                    f"🆔 ID: `{bot_id}`"
                ),
                parse_mode="Markdown"
            )
        except:
            pass
        
        await query.edit_message_text(f"❌ Bot ID `{bot_id}` (**{bot[2]}**) Rejected.")
        log_action(admin_id, "reject", f"bot_id={bot_id}")
    
    # ========== START ==========
    elif data.startswith("start_"):
        bot_id = int(data.split("_")[1])
        bot = get_bot_by_id(bot_id)
        
        if not bot:
            await query.answer("Bot not found", show_alert=True)
            return
        
        if bot[5] == "running" and is_process_running(bot[9]):
            await query.answer("Already running!", show_alert=True)
            return
        
        folder = bot[4]
        # If still in pending, move first
        if "pending_bots" in str(folder):
            dest = os.path.join(HOSTING_DIR, os.path.basename(folder))
            if os.path.exists(folder):
                shutil.move(folder, dest)
                logger.info(f"Moved bot {bot_id} from {folder} → {dest}")
            folder = dest
            update_bot_status(bot_id, bot[5], file_path=dest)  # update path only
        
        pid, error = start_bot_process(bot_id, folder, bot[3])
        
        if pid:
            update_bot_status(bot_id, "running", pid=pid, file_path=folder)
            await query.answer(f"Started! PID: {pid}", show_alert=True)
            log_action(admin_id, "start", f"bot_id={bot_id}")
        else:
            await query.answer(f"Failed: {error}", show_alert=True)
    
    # ========== STOP ==========
    elif data.startswith("stop_"):
        bot_id = int(data.split("_")[1])
        success, error = stop_bot_process(bot_id)
        
        if success:
            update_bot_status(bot_id, "stopped", pid=None)
            await query.answer("Stopped!", show_alert=True)
            log_action(admin_id, "stop", f"bot_id={bot_id}")
        else:
            await query.answer(f"Failed: {error}", show_alert=True)
    
    # ========== LOG ==========
    elif data.startswith("log_"):
        bot_id = int(data.split("_")[1])
        bot = get_bot_by_id(bot_id)
        
        if not bot:
            await query.answer("Bot not found", show_alert=True)
            return
        
        log_content = get_bot_log(bot_id, lines=45)
        
        if len(log_content) > 3500:
            log_content = "..." + log_content[-3500:]
        
        try:
            await query.message.reply_text(
                f"📜 **Log — Bot #{bot_id}** (`{bot[2]}`)\nStatus: `{bot[5]}`\n\n```\n{log_content}\n```",
                parse_mode="Markdown"
            )
        except Exception as e:
            await query.answer(f"Error: {e}", show_alert=True)
    
    # ========== DELETE ==========
    elif data.startswith("delete_"):
        bot_id = int(data.split("_")[1])
        bot = get_bot_by_id(bot_id)
        
        if not bot:
            await query.answer("Bot not found", show_alert=True)
            return
        
        bot_name = bot[2]
        success, error = delete_bot_completely(bot_id)
        
        if success:
            await query.answer(f"Deleted Bot #{bot_id}", show_alert=True)
            try:
                await query.edit_message_text(
                    f"🗑 **Bot Deleted Successfully!**\n\n"
                    f"🆔 ID: `{bot_id}`\n"
                    f"🤖 Name: `{bot_name}`\n\n"
                    f"ফাইল + প্রসেস + ডাটাবেস থেকে মুছে ফেলা হয়েছে।"
                )
            except:
                pass
            log_action(admin_id, "delete", f"bot_id={bot_id}")
        else:
            await query.answer(f"Failed: {error}", show_alert=True)
    
    # ========== PAGINATION ==========
    elif data.startswith("bots_page_"):
        try:
            page = int(data.split("_")[2])
        except:
            page = 0
        await query.answer()
        # Reuse all_bots with page
        class FakeUpdate:
            def __init__(self, query):
                self.callback_query = query
                self.effective_user = query.from_user
                self.message = None
        await all_bots(FakeUpdate(query), context, page=page)

# ==================== MESSAGE ROUTER ====================
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id
    
    if context.user_data.get("broadcast") and is_admin(user_id):
        await handle_broadcast(update, context)
        return

    
    if text == "📤 Upload Bot":
        return await upload_start(update, context)
    elif text == "📂 My Bots":
        await my_bots(update, context)
    elif text == "📊 Status":
        await status_command(update, context)
    elif text == "ℹ️ Help":
        await help_command(update, context)
    elif text == "🛠 Admin Panel":
        await admin_panel(update, context)
    elif text == "⏳ Pending Bots":
        await pending_bots(update, context)
    elif text == "📋 All Bots":
        await all_bots(update, context)
    elif text == "📊 Stats":
        await admin_stats(update, context)
    elif text == "🖥 Live Console":
        await live_console(update, context)
    elif text == "📢 Broadcast":
        await broadcast_start(update, context)
    elif text == "🔙 Main Menu":
        await update.message.reply_text("🏠 Main Menu", reply_markup=main_menu_keyboard(user_id))
    else:
        await update.message.reply_text(
            "অনুগ্রহ করে নিচের মেনু থেকে অপশন বেছে নিন।",
            reply_markup=main_menu_keyboard(user_id)
        )

# ==================== MAIN ====================
def main():
    ensure_dirs()
    init_db()
    
    print("=" * 55)
    print("🚀 Bot Hosting Bot Starting...")
    print(f"📁 Hosting Dir : {HOSTING_DIR}")
    print(f"📁 Pending Dir : {PENDING_DIR}")
    print(f"📁 Logs Dir    : {LOGS_DIR}")
    print(f"👑 Admins      : {ADMIN_IDS}")
    print("=" * 55)
    
    app = Application.builder().token(BOT_TOKEN).build()
    
    upload_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("^📤 Upload Bot$"), upload_start),
            CommandHandler("upload", upload_start),
        ],
        states={
            UPLOAD_FILE: [
                MessageHandler(filters.Document.ALL, receive_file),
                CommandHandler("cancel", cancel_upload),
            ],
            WAITING_BOT_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_bot_name),
                CommandHandler("cancel", cancel_upload),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_upload)],
    )
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("mybots", my_bots))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("pending", pending_bots))
    app.add_handler(CommandHandler("log", log_command))
    app.add_handler(CommandHandler("console", console_run))
    app.add_handler(upload_conv)
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    
    logger.info("✅ Bot is now running and waiting for updates...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()
