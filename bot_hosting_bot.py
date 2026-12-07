"""
Python Bot Hosting Platform — Master Bot
Features:
  • Upload .py / .zip → Plan থাকলে auto host & run
  • Firebase (Realtime DB) + SQLite fallback
  • Multi-admin with granular permissions
  • Plans, Deposits, Balance, Support
  • Start / Stop / Logs for hosted bots
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
    ConversationHandler,
)
from telegram.constants import ParseMode

import config
from database import (
    init_db, add_user, get_user, get_balance, add_balance, deduct_balance,
    set_balance, block_user, is_admin, is_main_admin, get_all_users, delete_user,
    update_user, get_admin_permissions, has_permission, get_all_admins,
    add_admin, remove_admin, set_admin_permissions,
    create_deposit, get_pending_deposits, get_deposit, approve_deposit, reject_deposit,
    add_bot, get_bot, get_user_bots, get_pending_bots, get_all_bots,
    update_bot_status, delete_bot_record, count_user_bots,
    get_all_plans, get_plan, create_plan, update_plan, delete_plan,
    activate_user_plan, get_active_user_plan, can_user_add_bot, user_has_active_plan,
    get_expired_active_plans, get_stats, log_action,
    create_support_ticket, get_support_tickets, get_support_ticket,
    reply_support_ticket, reject_support_ticket, is_support_enabled, set_support_enabled,
    fb_get_raw, fb_set_raw, fb_delete_raw, fb_list_children, fb_replace_root,
    get_platform_snapshot,
    add_payment_method, get_payment_methods, get_payment_method,
    update_payment_method, delete_payment_method,
)
from worker_manager import (
    ensure_dirs, start_bot_worker, stop_bot_worker, stop_user_bots, start_user_bots,
    start_all_workers, stop_all_workers, get_bot_log, delete_bot_files, running_count,
    find_main_py, extract_if_zip,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def money(amount) -> str:
    cur = getattr(config, "CURRENCY", "৳")
    try:
        a = float(amount or 0)
    except (TypeError, ValueError):
        a = 0.0
    return f"{cur}{a:.0f}" if a == int(a) else f"{cur}{a:.2f}"


# Conversation states
(
    DEP_AMOUNT, DEP_METHOD, DEP_TX,
    UPLOAD_FILE, WAITING_BOT_NAME,
    ADMIN_SET_BAL_ID, ADMIN_SET_BAL_AMT,
    ADM_PLAN_NAME, ADM_PLAN_PRICE, ADM_PLAN_DAYS, ADM_PLAN_LIMIT,
    ADMIN_BROADCAST,
    USER_SUPPORT_MSG, ADMIN_SUPPORT_REPLY,
    ADMIN_USER_SEARCH, ADMIN_USER_EDIT_BAL,
    ADM_ADD_ADMIN_ID, ADM_ADD_ADMIN_PERMS,
    FB_PATH_INPUT, FB_EDIT_JSON, FB_UPLOAD_JSON,
    PAY_NAME, PAY_NUMBER,
) = range(23)


# ====================== KEYBOARDS ======================

async def main_kb(user_id: int = 0):
    rows = [
        [KeyboardButton("📦 Plans"), KeyboardButton("📤 Upload Bot")],
        [KeyboardButton("🤖 My Bots"), KeyboardButton("💰 Balance")],
        [KeyboardButton("💳 Deposit"), KeyboardButton("🛟 Support")],
        [KeyboardButton("ℹ️ Help")],
    ]
    # Main and database-managed admins see this entry in their personal menu.
    # Ordinary users never receive an Admin Panel button.
    if int(user_id or 0) and await is_admin(int(user_id)):
        rows.append([KeyboardButton("🛠 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def admin_kb(user_id: int):
    """Build admin panel based on permissions."""
    buttons = []
    if await has_permission(user_id, "deposits"):
        buttons.append([InlineKeyboardButton("📥 Pending Deposits", callback_data="adm_deposits")])
    if await has_permission(user_id, "payments") or await has_permission(user_id, "deposits"):
        buttons.append([InlineKeyboardButton("💳 Payment Methods", callback_data="adm_payments")])
    if await has_permission(user_id, "bots"):
        # Pending approve removed — plan users auto-host
        buttons.append([InlineKeyboardButton("🤖 All Hosted Bots", callback_data="adm_all_bots")])
    if await has_permission(user_id, "plans"):
        buttons.append([InlineKeyboardButton("📦 Plan Management", callback_data="adm_plans")])
    if await has_permission(user_id, "users"):
        buttons.append([InlineKeyboardButton("👥 User Data Mgmt", callback_data="adm_users")])
        buttons.append([InlineKeyboardButton("👤 Set User Balance", callback_data="adm_set_bal")])
    if await has_permission(user_id, "admins") or await is_main_admin(user_id):
        buttons.append([InlineKeyboardButton("👑 Admin Management", callback_data="adm_admins")])
    if await has_permission(user_id, "firebase"):
        buttons.append([InlineKeyboardButton("🔥 Firebase Management", callback_data="adm_fb")])
    if await has_permission(user_id, "broadcast"):
        buttons.append([InlineKeyboardButton("📢 Broadcast", callback_data="adm_broadcast")])
    if await has_permission(user_id, "support"):
        buttons.append([InlineKeyboardButton("🛟 Support Management", callback_data="adm_support")])
    if await has_permission(user_id, "stats"):
        buttons.append([InlineKeyboardButton("📊 Stats", callback_data="adm_stats")])
    buttons.append([InlineKeyboardButton("🔙 Close", callback_data="adm_close")])
    return InlineKeyboardMarkup(buttons)


# ====================== START / HELP / BALANCE ======================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    plan = await get_active_user_plan(user.id)
    plan_line = ""
    if plan:
        plan_line = (
            f"\n📦 Active Plan: <b>{html.escape(str(plan.get('plan_name') or 'Plan'))}</b>"
            f" (Limit: {plan.get('bot_limit', 0)} bots)"
        )
    text = (
        f"👋 <b>Welcome to Bot Hosting Platform</b>\n\n"
        f"নিজের Python Telegram Bot হোস্ট করুন — .py বা .zip আপলোড করুন।\n\n"
        f"╭──────────────────╮\n"
        f"│  📦 Plans — প্ল্যান কিনুন\n"
        f"│  📤 Upload Bot — বট আপলোড\n"
        f"│  💳 Deposit — ব্যালেন্স যোগ\n"
        f"│  💰 Balance — ব্যালেন্স দেখুন\n"
        f"│  🤖 My Bots — আপনার বটগুলো\n"
        f"╰──────────────────╯"
        f"{plan_line}"
    )
    await update.message.reply_text(text, reply_markup=await main_kb(user.id), parse_mode=ParseMode.HTML)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "ℹ️ <b>Help</b>\n\n"
        "<b>Bot Host করার ধাপ:</b>\n"
        "1. 📦 Plans থেকে প্ল্যান কিনুন\n"
        "2. 💳 Deposit করে balance রাখুন\n"
        "3. 📤 Upload Bot → .py বা .zip পাঠান\n"
        "4. Plan থাকলে upload করেই auto start হবে\n"
        "5. 🤖 My Bots থেকে Start / Stop / Log\n\n"
        f"Min deposit: <b>{money(config.MIN_DEPOSIT)}</b>\n"
        f"Max file size: <b>{config.MAX_FILE_SIZE_MB} MB</b>\n\n"
        "সমস্যা হলে 🛟 Support ব্যবহার করুন।"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    bal = await get_balance(user.id)
    n = await count_user_bots(user.id)
    plan = await get_active_user_plan(user.id)
    plan_txt = "নেই"
    if plan:
        plan_txt = f"{html.escape(str(plan.get('plan_name') or ''))} ({plan.get('bot_limit', 0)} bots)"
    await update.message.reply_text(
        f"💰 <b>Account Balance</b>\n\n"
        f"╭──────────────────╮\n"
        f"│  💵 <code>{money(bal)}</code>\n"
        f"│  🤖 Hosted bots: <code>{n}</code>\n"
        f"│  📦 Plan: {plan_txt}\n"
        f"╰──────────────────╯",
        parse_mode=ParseMode.HTML,
    )


# ====================== DEPOSIT ======================

async def deposit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    methods = await get_payment_methods(only_enabled=True)
    lines = [
        f"💳 <b>Deposit</b>\n",
        f"Min deposit: <b>{money(config.MIN_DEPOSIT)}</b>\n",
    ]
    buttons = []
    if methods:
        lines.append("<b>Payment Methods:</b>\n")
        for m in methods:
            name = html.escape(str(m.get("name") or "Pay"))
            num = html.escape(str(m.get("number") or ""))
            lines.append(f"• <b>{name}</b>: <code>{num}</code>\n")
            buttons.append([InlineKeyboardButton(
                f"💰 {m.get('name') or 'Pay'}",
                callback_data=f"dep_m_{m.get('id')}",
            )])
    else:
        lines.append(
            "\n⚠️ Admin এখনো কোনো payment method যোগ করেননি।\n"
            "Admin Panel → Payment Methods থেকে add করুন।\n"
        )
    lines.append("\nপেমেন্ট করে নিচের বাটন চাপুন → TX সাবমিট করুন।")
    buttons.append([InlineKeyboardButton("✅ I Paid — Submit TX", callback_data="dep_start")])
    await update.message.reply_text(
        "".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def dep_method_pick_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User tapped a payment method button — prefill method name."""
    query = update.callback_query
    await query.answer()
    try:
        mid = int(query.data.split("_")[-1])
    except Exception:
        return DEP_AMOUNT
    m = await get_payment_method(mid)
    if m:
        context.user_data["dep_method"] = str(m.get("name") or "Pay")
        context.user_data["dep_pay_number"] = str(m.get("number") or "")
        await query.edit_message_text(
            f"💳 Method: <b>{html.escape(context.user_data['dep_method'])}</b>\n"
            f"Number: <code>{html.escape(context.user_data['dep_pay_number'])}</code>\n\n"
            f"Amount লিখুন (min {money(config.MIN_DEPOSIT)}):\n/cancel বাতিল।",
            parse_mode=ParseMode.HTML,
        )
    else:
        await query.edit_message_text(
            f"💳 Deposit Amount লিখুন (min {money(config.MIN_DEPOSIT)}):\n/cancel বাতিল।"
        )
    return DEP_AMOUNT


async def dep_start_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        f"💳 Deposit Amount লিখুন (min {money(config.MIN_DEPOSIT)}):\n/cancel দিয়ে বাতিল।"
    )
    return DEP_AMOUNT


async def dep_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        amount = float(update.message.text.strip())
        if amount < config.MIN_DEPOSIT:
            await update.message.reply_text(f"❌ Minimum {money(config.MIN_DEPOSIT)} লাগবে।")
            return DEP_AMOUNT
        context.user_data["dep_amount"] = amount
        # If method already chosen from button, skip asking
        if context.user_data.get("dep_method"):
            await update.message.reply_text("TX ID / Transaction ID / Reference লিখুন:")
            return DEP_TX
        await update.message.reply_text("পেমেন্ট মেথড লিখুন (bKash / Nagad / …):")
        return DEP_METHOD
    except ValueError:
        await update.message.reply_text("❌ সঠিক সংখ্যা লিখুন।")
        return DEP_AMOUNT


async def dep_method(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["dep_method"] = update.message.text.strip()[:50]
    await update.message.reply_text("TX ID / Transaction ID / Reference লিখুন:")
    return DEP_TX


async def dep_tx(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    amount = context.user_data.get("dep_amount")
    method = context.user_data.get("dep_method", "unknown")
    tx_id = update.message.text.strip()[:200]
    if not amount:
        await update.message.reply_text("❌ Session expired. আবার Deposit করুন।")
        return ConversationHandler.END
    dep_id = await create_deposit(user.id, amount, method, tx_id)
    notify = (
        f"💳 <b>New Deposit Request</b> #{dep_id}\n\n"
        f"User: <code>{user.id}</code> @{html.escape(user.username or '-')}\n"
        f"Amount: <b>{money(amount)}</b>\n"
        f"Method: {html.escape(method)}\n"
        f"TX: <code>{html.escape(tx_id)}</code>\n\n"
        f"/admin → Pending Deposits"
    )
    for aid in config.ADMIN_IDS:
        try:
            await context.bot.send_message(aid, notify, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    # also notify other admins with deposits permission
    for a in await get_all_admins():
        uid = int(a.get("user_id") or 0)
        if uid in config.ADMIN_IDS:
            continue
        if "deposits" in (a.get("permissions") or []):
            try:
                await context.bot.send_message(uid, notify, parse_mode=ParseMode.HTML)
            except Exception:
                pass
    await update.message.reply_text(
        f"✅ Deposit request #{dep_id} সাবমিট হয়েছে।\n"
        f"Amount: {money(amount)}\n"
        f"Admin approve করলে balance যোগ হবে।",
        reply_markup=await main_kb(user.id),
    )
    context.user_data.pop("dep_amount", None)
    context.user_data.pop("dep_method", None)
    return ConversationHandler.END


# ====================== UPLOAD BOT ======================

async def upload_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    ok, msg = await can_user_add_bot(user.id)
    if not ok:
        await update.message.reply_text(
            f"❌ <b>Upload করা যাচ্ছে না</b>\n\n{html.escape(msg)}\n\n"
            f"📦 Plans বাটন থেকে প্ল্যান কিনুন।\n"
            f"Active plan থাকলে <b>যত খুশি</b> Python file (.py / .zip) add করতে পারবেন।",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    plan = await get_active_user_plan(user.id)
    current = await count_user_bots(user.id)
    exp = ((plan or {}).get("expires_at") or "")[:10]
    await update.message.reply_text(
        f"📤 <b>Upload Bot</b>\n\n"
        f"Plan: <b>{html.escape(str((plan or {}).get('plan_name') or ''))}</b>\n"
        f"Expires: <code>{html.escape(exp)}</code>\n"
        f"Your files: <code>{current}</code> (unlimited while plan active)\n\n"
        f"যেকোনো Python bot: <b>.py</b> বা <b>.zip</b> পাঠান (max {config.MAX_FILE_SIZE_MB} MB)।\n"
        f"/cancel দিয়ে বাতিল।",
        parse_mode=ParseMode.HTML,
    )
    return UPLOAD_FILE


async def receive_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    doc = update.message.document
    if not doc:
        await update.message.reply_text("❌ ফাইল পাঠান (.py বা .zip)")
        return UPLOAD_FILE
    name = (doc.file_name or "").lower()
    if not (name.endswith(".py") or name.endswith(".zip")):
        await update.message.reply_text("❌ শুধু .py বা .zip সাপোর্টেড।")
        return UPLOAD_FILE
    size_mb = (doc.file_size or 0) / (1024 * 1024)
    if size_mb > config.MAX_FILE_SIZE_MB:
        await update.message.reply_text(f"❌ ফাইল বড় (max {config.MAX_FILE_SIZE_MB} MB)")
        return UPLOAD_FILE
    ok, msg = await can_user_add_bot(user.id)
    if not ok:
        await update.message.reply_text(f"❌ {msg}")
        return ConversationHandler.END

    ensure_dirs()
    pending_folder = Path(config.PENDING_DIR) / f"u{user.id}_{int(datetime.now().timestamp())}"
    pending_folder.mkdir(parents=True, exist_ok=True)
    dest = pending_folder / (doc.file_name or "bot.py")
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(custom_path=str(dest))
    except Exception as e:
        await update.message.reply_text(f"❌ Download failed: {e}")
        shutil.rmtree(pending_folder, ignore_errors=True)
        return ConversationHandler.END

    context.user_data["upload_path"] = str(pending_folder)
    context.user_data["upload_filename"] = doc.file_name or "bot.py"
    await update.message.reply_text(
        "✅ ফাইল রিসিভ হয়েছে।\n\n🏷 এই bot-এর <b>Display Name</b> দিন:\n"
        "Example: <code>My Shop Bot</code>",
        parse_mode=ParseMode.HTML,
    )
    return WAITING_BOT_NAME


async def receive_bot_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Active plan থাকলে approve লাগে না — auto host + start."""
    user = update.effective_user
    name = (update.message.text or "").strip()
    if name.startswith("/") or len(name) < 2:
        await update.message.reply_text("❌ Valid name দিন (কমপক্ষে ২ অক্ষর)।")
        return WAITING_BOT_NAME
    if len(name) > 64:
        name = name[:64]

    folder = context.user_data.get("upload_path")
    filename = context.user_data.get("upload_filename")
    if not folder or not filename:
        await update.message.reply_text("❌ Session expired. আবার Upload করুন।")
        return ConversationHandler.END

    ok, msg = await can_user_add_bot(user.id)
    if not ok:
        shutil.rmtree(folder, ignore_errors=True)
        await update.message.reply_text(f"❌ {msg}")
        return ConversationHandler.END

    wait = await update.message.reply_text("⏳ Hosting & starting…")

    bot_id = await add_bot(user.id, name, filename, folder)
    b = await get_bot(bot_id)
    started, result_msg = await _host_and_start_bot(bot_id, user.id, b or {})

    notify = (
        f"🚀 <b>Bot Auto-Hosted</b> #{bot_id}\n\n"
        f"User: <code>{user.id}</code> @{html.escape(user.username or '-')}\n"
        f"Name: <b>{html.escape(name)}</b>\n"
        f"File: <code>{html.escape(filename)}</code>\n"
        f"Status: {'🟢 running' if started else '⚠️ ' + html.escape(str(result_msg)[:120])}"
    )
    for aid in config.ADMIN_IDS:
        try:
            await context.bot.send_message(aid, notify, parse_mode=ParseMode.HTML)
        except Exception:
            pass

    if started:
        text = (
            f"🎉 <b>Bot Hosted & Running!</b>\n\n"
            f"ID: <code>#{bot_id}</code>\n"
            f"Name: <b>{html.escape(name)}</b>\n"
            f"Status: 🟢 running\n\n"
            f"🤖 My Bots থেকে Stop / Logs দেখুন।"
        )
    else:
        text = (
            f"⚠️ <b>Bot saved — start failed</b>\n\n"
            f"ID: <code>#{bot_id}</code>\n"
            f"Name: <b>{html.escape(name)}</b>\n"
            f"Error: <code>{html.escape(str(result_msg)[:250])}</code>\n\n"
            f"সাধারণ কারণ:\n"
            f"• Project-এর bot token invalid (401 Unauthorized)\n"
            f"• Token BotFather থেকে নতুন নিন\n"
            f"• Missing package / wrong entrypoint\n\n"
            f"Token ঠিক করে আবার Upload করুন, বা My Bots → Start try করুন।"
        )
    try:
        await wait.edit_text(text, parse_mode=ParseMode.HTML)
    except Exception:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=await main_kb(user.id))

    context.user_data.pop("upload_path", None)
    context.user_data.pop("upload_filename", None)
    return ConversationHandler.END


# ====================== MY BOTS ======================

async def my_bots_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    has_plan = await user_has_active_plan(user.id)
    if not has_plan:
        try:
            await stop_user_bots(user.id)
        except Exception as e:
            logger.error(f"my_bots enforce stop: {e}")
    bots = await get_user_bots(user.id)
    if not bots:
        await update.message.reply_text("🤖 কোনো hosted bot নেই।\n📤 Upload Bot দিয়ে শুরু করুন।")
        return
    header = f"🤖 <b>My Bots</b> ({len(bots)})"
    if not has_plan:
        header += "\n⏳ <b>Plan Expired</b> — Start/Stop বন্ধ।"
    buttons = []
    for b in bots:
        st = b.get("status") or "?"
        icon = {"running": "🟢", "approved": "🟡", "stopped": "🔴", "pending": "⏳", "error": "⚠️", "rejected": "❌"}.get(st, "⚪")
        dname = b.get("bot_name") or "?"
        buttons.append([InlineKeyboardButton(
            f"{icon} #{b.get('id')} {dname} [{st}]",
            callback_data=f"mybot_{b.get('id')}",
        )])
    await update.message.reply_text(header, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def mybot_detail_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        bid = int(query.data.split("_")[1])
    except Exception:
        return
    b = await get_bot(bid)
    if not b:
        await query.edit_message_text("❌ Not found.")
        return
    owner_id = int(b.get("user_id") or 0)
    is_owner = owner_id == query.from_user.id
    admin = await is_admin(query.from_user.id)
    if not is_owner and not admin:
        await query.edit_message_text("❌ Not found.")
        return
    st = b.get("status") or "?"
    dname = b.get("bot_name") or "?"
    has_plan = await user_has_active_plan(owner_id) if owner_id else False
    if is_owner and not has_plan and st == "running":
        try:
            await stop_bot_worker(bid)
            st = "stopped"
        except Exception:
            pass
    text = (
        f"🤖 <b>Bot #{b.get('id')}</b>\n\n"
        f"Name: <b>{html.escape(str(dname))}</b>\n"
        f"File: <code>{html.escape(str(b.get('original_filename') or '-'))}</code>\n"
        f"Status: <b>{st}</b>\n"
        f"Uploaded: {html.escape(str(b.get('uploaded_at') or '-')[:19])}\n"
    )
    if b.get("last_error"):
        text += f"\n⚠️ Error: <code>{html.escape(str(b.get('last_error') or '')[:150])}</code>"
    if not has_plan and is_owner:
        text += "\n\n⏳ Plan Expired — control বন্ধ।"

    buttons = []
    can_control = admin or (is_owner and has_plan and st not in ("pending", "rejected"))
    if can_control:
        if st == "running":
            buttons.append([InlineKeyboardButton("⏹ Stop", callback_data=f"mybot_stop_{bid}")])
        elif st in ("approved", "stopped", "error"):
            buttons.append([InlineKeyboardButton("▶️ Start", callback_data=f"mybot_start_{bid}")])
        buttons.append([InlineKeyboardButton("📋 Logs", callback_data=f"mybot_log_{bid}")])
        buttons.append([InlineKeyboardButton("🗑 Delete", callback_data=f"mybot_del_{bid}")])
    elif is_owner and not has_plan:
        buttons.append([InlineKeyboardButton("📦 Buy Plan", callback_data="plans_back")])
    buttons.append([InlineKeyboardButton("🔙 My Bots", callback_data="mybots_list")])
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def mybots_list_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    bots = await get_user_bots(query.from_user.id)
    if not bots:
        await query.edit_message_text("কোনো bot নেই।")
        return
    buttons = []
    for b in bots:
        st = b.get("status") or "?"
        icon = "🟢" if st == "running" else "🔴"
        dname = b.get("bot_name") or "?"
        buttons.append([InlineKeyboardButton(
            f"{icon} #{b.get('id')} {dname}",
            callback_data=f"mybot_{b.get('id')}",
        )])
    await query.edit_message_text(
        f"🤖 <b>My Bots</b> ({len(bots)})",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def mybot_stop_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        return
    admin = await is_admin(query.from_user.id)
    is_owner = int(b.get("user_id") or 0) == query.from_user.id
    if not admin and not is_owner:
        return
    if not admin and not await user_has_active_plan(query.from_user.id):
        await query.answer("⏳ Plan expired", show_alert=True)
        return
    await stop_bot_worker(bid)
    await query.answer("Stopped", show_alert=True)
    query.data = f"mybot_{bid}"
    await mybot_detail_cb(update, context)


async def mybot_start_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Starting...")
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        return
    admin = await is_admin(query.from_user.id)
    is_owner = int(b.get("user_id") or 0) == query.from_user.id
    if not admin and not is_owner:
        return
    if not admin and not await user_has_active_plan(query.from_user.id):
        await query.answer("⏳ Plan expired", show_alert=True)
        return
    ok = await start_bot_worker(bid)
    await query.answer("Started ✅" if ok else "Start failed", show_alert=True)
    query.data = f"mybot_{bid}"
    await mybot_detail_cb(update, context)


async def mybot_log_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        return
    admin = await is_admin(query.from_user.id)
    is_owner = int(b.get("user_id") or 0) == query.from_user.id
    if not admin and not is_owner:
        return
    log_txt = get_bot_log(bid, 35)
    text = f"📋 <b>Logs — Bot #{bid}</b>\n\n<pre>{html.escape(log_txt[-3500:])}</pre>"
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Refresh", callback_data=f"mybot_log_{bid}")],
            [InlineKeyboardButton("🔙", callback_data=f"mybot_{bid}")],
        ]),
    )


async def mybot_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        return
    admin = await is_admin(query.from_user.id)
    is_owner = int(b.get("user_id") or 0) == query.from_user.id
    if not admin and not is_owner:
        return
    if not admin and not await user_has_active_plan(query.from_user.id):
        await query.answer("⏳ Plan expired", show_alert=True)
        return
    delete_bot_files(bid, b.get("file_path"))
    await delete_bot_record(bid)
    await query.edit_message_text(f"🗑 Bot #{bid} deleted.")


# ====================== PLANS (USER) ======================

async def plans_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    plans = await get_all_plans(only_available=True)
    active = await get_active_user_plan(user.id)
    if active:
        exp = (active.get("expires_at") or "")[:10]
        header = (
            f"📦 <b>Your Active Plan</b>\n"
            f"• {html.escape(str(active.get('plan_name') or 'Plan'))}\n"
            f"• Files: <b>Unlimited</b> (plan active থাকতে)\n"
            f"• Expires: <code>{exp}</code>\n\n"
            f"Plan শেষ হলে সব bot auto-stop হবে।\n\n"
        )
    else:
        header = (
            "📦 <b>No active plan</b> — নিচে থেকে কিনুন।\n"
            "Plan থাকলে যত খুশি .py / .zip host করতে পারবেন।\n\n"
        )
    if not plans:
        await update.message.reply_text(header + "কোনো প্ল্যান পাওয়া যায়নি।", parse_mode=ParseMode.HTML)
        return
    text = header + "<b>Available Plans</b>\n\n"
    buttons = []
    for p in plans:
        text += (
            f"💎 <b>PLAN {p.get('id')}</b>\n"
            f"📦 {html.escape(str(p.get('name') or ''))}\n"
            f"💰 Price: {money(p.get('price') or 0)}\n"
            f"⏱ Duration: {p.get('duration_days', 0)} days\n"
            f"🤖 Host: <b>Unlimited files</b>\n\n"
        )
        buttons.append([InlineKeyboardButton(
            f"🛒 BUY PLAN • {money(p.get('price') or 0)}",
            callback_data=f"buy_plan_{p.get('id')}",
        )])
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def buy_plan_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        plan_id = int(query.data.split("_")[-1])
    except Exception:
        await query.edit_message_text("❌ Invalid plan.")
        return
    plan = await get_plan(plan_id)
    if not plan or (plan.get("status") or "") != "available":
        await query.edit_message_text("❌ এই প্ল্যান available নেই।")
        return
    user = query.from_user
    bal = await get_balance(user.id)
    price = float(plan.get("price") or 0)
    if bal < price:
        await query.edit_message_text(
            f"❌ <b>Insufficient Balance</b>\n\n"
            f"Plan: {html.escape(str(plan.get('name') or ''))}\n"
            f"Price: {money(price)}\nYour balance: {money(bal)}\n\nআগে 💳 Deposit করুন।",
            parse_mode=ParseMode.HTML,
        )
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm Purchase", callback_data=f"confirm_plan_{plan_id}")],
        [InlineKeyboardButton("❌ Cancel", callback_data="plans_back")],
    ])
    await query.edit_message_text(
        f"🛒 <b>Confirm Purchase</b>\n\n"
        f"📦 {html.escape(str(plan.get('name') or ''))}\n"
        f"💰 Price: <b>{money(price)}</b>\n"
        f"⏱ Duration: {plan.get('duration_days', 0)} days\n"
        f"🤖 Host: <b>Unlimited files</b> during plan\n\n"
        f"Balance after: {money(bal - price)}",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )


async def confirm_plan_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Processing…")
    try:
        plan_id = int(query.data.split("_")[-1])
    except Exception:
        await query.edit_message_text("❌ Invalid plan.")
        return
    user = query.from_user
    try:
        plan = await get_plan(plan_id)
        if not plan or (plan.get("status") or "") != "available":
            await query.edit_message_text("❌ এই প্ল্যান available নেই।")
            return
        bal = await get_balance(user.id)
        price = float(plan.get("price") or 0)
        if bal < price:
            await query.edit_message_text(
                f"❌ Insufficient balance.\nNeed {money(price)}, have {money(bal)}.\n"
                f"আগে 💳 Deposit করুন।",
            )
            return
        ok = await activate_user_plan(user.id, plan_id)
        if not ok:
            await query.edit_message_text(
                "❌ Purchase failed (system error)। আবার try করুন বা Admin কে জানান।"
            )
            return
        bal = await get_balance(user.id)
        started = 0
        try:
            started = await start_user_bots(user.id)
        except Exception as e:
            logger.error(f"auto-start after plan: {e}")
        extra = f"\n▶️ <b>{started}</b> টি পুরনো bot auto-start হয়েছে।" if started else ""
        await query.edit_message_text(
            f"✅ <b>Plan Activated!</b>\n\n"
            f"📦 {html.escape(str(plan.get('name') or ''))}\n"
            f"🤖 Unlimited file host\n"
            f"⏱ Duration: {plan.get('duration_days', 0)} days\n"
            f"💰 New balance: {money(bal)}{extra}\n\n"
            f"এখন 📤 Upload Bot দিয়ে যত খুশি .py/.zip add করুন।\n"
            f"Plan expire হলে সব auto-stop হবে।",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.error(f"confirm_plan_cb: {e}", exc_info=True)
        try:
            await query.edit_message_text(
                f"❌ Error: <code>{html.escape(str(e)[:180])}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


async def plans_back_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    # re-show plans via synthetic message path
    class _Fake:
        pass
    fake = _Fake()
    fake.message = query.message
    fake.effective_user = query.from_user
    # edit instead
    plans = await get_all_plans(only_available=True)
    active = await get_active_user_plan(query.from_user.id)
    if active:
        exp = (active.get("expires_at") or "")[:10]
        header = (
            f"📦 <b>Your Active Plan</b>\n"
            f"• {html.escape(str(active.get('plan_name') or 'Plan'))}\n"
            f"• Files: <b>Unlimited</b>\n"
            f"• Expires: <code>{exp}</code>\n\n"
        )
    else:
        header = "📦 <b>No active plan</b> — নিচে থেকে কিনুন।\n\n"
    if not plans:
        await query.edit_message_text(header + "কোনো প্ল্যান নেই।", parse_mode=ParseMode.HTML)
        return
    text = header + "<b>Available Plans</b>\n\n"
    buttons = []
    for p in plans:
        text += (
            f"💎 <b>PLAN {p.get('id')}</b>\n"
            f"📦 {html.escape(str(p.get('name') or ''))}\n"
            f"💰 Price: {money(p.get('price') or 0)}\n"
            f"⏱ {p.get('duration_days', 0)} days | 🤖 Unlimited files\n\n"
        )
        buttons.append([InlineKeyboardButton(
            f"🛒 BUY • {money(p.get('price') or 0)}",
            callback_data=f"buy_plan_{p.get('id')}",
        )])
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


# ====================== ADMIN PANEL ======================

async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    kb = await admin_kb(update.effective_user.id)
    await update.message.reply_text("🛠 <b>Admin Panel</b>", reply_markup=kb, parse_mode=ParseMode.HTML)


async def adm_back_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await is_admin(query.from_user.id):
        return
    kb = await admin_kb(query.from_user.id)
    await query.edit_message_text("🛠 Admin Panel", reply_markup=kb)


async def adm_close_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("Closed.")


async def adm_stats_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "stats"):
        await query.answer("No access", show_alert=True)
        return
    s = await get_stats()
    await query.edit_message_text(
        f"📊 <b>Stats</b>\n\n"
        f"Users: {s['users']}\n"
        f"Hosted bots: {s['bots']} (running: {s['running']})\n"
        f"Pending bots: {s['pending_bots']}\n"
        f"Pending deposits: {s['pending_deposits']}\n"
        f"Live workers: {running_count()}",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_back")]]),
    )


# ----- Deposits admin -----

async def adm_deposits_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "deposits"):
        await query.answer("No access", show_alert=True)
        return
    rows = await get_pending_deposits()
    if not rows:
        await query.edit_message_text(
            "কোনো pending deposit নেই।",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_back")]]),
        )
        return
    buttons = []
    for d in rows:
        buttons.append([InlineKeyboardButton(
            f"#{d['id']} {money(d['amount'])} | {d['user_id']}",
            callback_data=f"adm_dep_{d['id']}",
        )])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(f"📥 Pending Deposits ({len(rows)})", reply_markup=InlineKeyboardMarkup(buttons))


async def adm_dep_view_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "deposits"):
        return
    dep_id = int(query.data.split("_")[-1])
    d = await get_deposit(dep_id)
    if not d:
        await query.edit_message_text("Not found")
        return
    text = (
        f"💳 Deposit #{d['id']}\n"
        f"User: <code>{d['user_id']}</code>\n"
        f"Amount: <b>{money(d['amount'])}</b>\n"
        f"Method: {html.escape(str(d.get('method') or '-'))}\n"
        f"TX: <code>{html.escape(str(d.get('tx_id') or '-'))}</code>\n"
        f"Status: {d.get('status')}\n"
        f"Time: {d.get('created_at')}"
    )
    buttons = []
    if d.get("status") == "pending":
        buttons.append([
            InlineKeyboardButton("✅ Approve", callback_data=f"adm_depok_{dep_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"adm_deprej_{dep_id}"),
        ])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_deposits")])
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def adm_dep_approve_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "deposits"):
        return
    dep_id = int(query.data.split("_")[-1])
    d = await get_deposit(dep_id)
    ok = await approve_deposit(dep_id, query.from_user.id)
    if ok and d:
        try:
            await context.bot.send_message(
                int(d["user_id"]),
                f"✅ Deposit #{dep_id} approved!\n+{money(float(d['amount']))} balance যোগ হয়েছে।",
            )
        except Exception:
            pass
        await log_action(query.from_user.id, "approve_deposit", f"#{dep_id}")
        await query.answer("Approved ✅", show_alert=True)
    else:
        await query.answer("Failed", show_alert=True)
    await adm_deposits_cb(update, context)


async def adm_dep_reject_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "deposits"):
        return
    dep_id = int(query.data.split("_")[-1])
    d = await get_deposit(dep_id)
    ok = await reject_deposit(dep_id, query.from_user.id)
    if ok and d:
        try:
            await context.bot.send_message(int(d["user_id"]), f"❌ Deposit #{dep_id} rejected.")
        except Exception:
            pass
        await query.answer("Rejected", show_alert=True)
    await adm_deposits_cb(update, context)


# ----- Pending / All bots admin -----

async def adm_pending_bots_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        await query.answer("No access", show_alert=True)
        return
    rows = await get_pending_bots()
    if not rows:
        await query.edit_message_text(
            "কোনো pending bot নেই।",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_back")]]),
        )
        return
    buttons = []
    for b in rows:
        buttons.append([InlineKeyboardButton(
            f"#{b['id']} {b.get('bot_name') or '?'} | {b.get('user_id')}",
            callback_data=f"adm_pbot_{b['id']}",
        )])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(f"⏳ Pending Bots ({len(rows)})", reply_markup=InlineKeyboardMarkup(buttons))


async def adm_pbot_view_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        await query.edit_message_text("Not found")
        return
    text = (
        f"📤 Bot Upload #{b['id']}\n"
        f"User: <code>{b.get('user_id')}</code>\n"
        f"Name: <b>{html.escape(str(b.get('bot_name') or ''))}</b>\n"
        f"File: <code>{html.escape(str(b.get('original_filename') or ''))}</code>\n"
        f"Status: {b.get('status')}\n"
        f"Time: {b.get('uploaded_at')}"
    )
    buttons = []
    if b.get("status") == "pending":
        buttons.append([
            InlineKeyboardButton("✅ Approve & Start", callback_data=f"adm_botok_{bid}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"adm_botrej_{bid}"),
        ])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_pending_bots")])
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def _host_and_start_bot(bot_id: int, by_user_id: int, bot) -> tuple[bool, str]:
    """Move upload folder → hosted_bots/bot_X, then start process. No admin approve."""
    ensure_dirs()
    src_path = Path(bot.get("file_path") or "")
    dest = Path(config.HOSTING_DIR) / f"bot_{bot_id}"
    try:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        if src_path.exists():
            shutil.move(str(src_path), str(dest))
        else:
            # already under hosted?
            if not dest.exists():
                return False, "Source folder missing"
        extract_if_zip(str(dest), bot.get("original_filename") or "")
        main_py = find_main_py(str(dest))
        if not main_py:
            await update_bot_status(
                bot_id, "error", approved_by=by_user_id, file_path=str(dest),
                last_error="No .py entrypoint found (main.py / bot.py / ...)",
            )
            return False, "No .py entrypoint found"
        await update_bot_status(bot_id, "approved", approved_by=by_user_id, file_path=str(dest))
        # refresh path for worker
        ok = await start_bot_worker(bot_id)
        if ok:
            return True, "running"
        # pull last_error
        b2 = await get_bot(bot_id)
        err = (b2 or {}).get("last_error") or "start failed"
        # friendlier token errors
        low = str(err).lower()
        if "401" in low or "unauthorized" in low:
            err = "Bot token invalid (401 Unauthorized). Project-এর ভিতরের token ঠিক করুন।"
        return False, str(err)[:250]
    except Exception as e:
        logger.error(f"host_and_start bot #{bot_id}: {e}", exc_info=True)
        try:
            await update_bot_status(bot_id, "error", last_error=str(e)[:200])
        except Exception:
            pass
        return False, str(e)[:150]


async def adm_bot_approve_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Approving...")
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b or b.get("status") != "pending":
        await query.answer("Not pending", show_alert=True)
        return
    ok, msg = await _host_and_start_bot(bid, query.from_user.id, b)
    try:
        await context.bot.send_message(
            int(b["user_id"]),
            f"{'✅' if ok else '⚠️'} Bot #{bid} <b>{html.escape(str(b.get('bot_name') or ''))}</b> "
            f"{'approved & started!' if ok else 'approved — ' + html.escape(msg)}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    await log_action(query.from_user.id, "approve_bot", f"#{bid} {msg}")
    await query.answer(msg, show_alert=True)
    try:
        await query.edit_message_text(f"✅ Bot #{bid}: {msg}")
    except Exception:
        pass


async def adm_bot_reject_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        return
    # cleanup pending files
    try:
        fp = b.get("file_path")
        if fp and Path(fp).exists():
            shutil.rmtree(fp, ignore_errors=True)
    except Exception:
        pass
    await update_bot_status(bid, "rejected", approved_by=query.from_user.id, notes="rejected by admin")
    try:
        await context.bot.send_message(int(b["user_id"]), f"❌ Bot #{bid} reject করা হয়েছে।")
    except Exception:
        pass
    await query.answer("Rejected", show_alert=True)
    try:
        await query.edit_message_text(f"❌ Bot #{bid} rejected.")
    except Exception:
        pass


async def adm_all_bots_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bots = await get_all_bots()
    if not bots:
        await query.edit_message_text(
            "No hosted bots.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_back")]]),
        )
        return
    buttons = []
    for b in bots[:50]:
        st = b.get("status") or "?"
        icon = "🟢" if st == "running" else ("⏳" if st == "pending" else "🔴")
        buttons.append([InlineKeyboardButton(
            f"{icon} #{b['id']} {b.get('bot_name') or '?'} [{st}]",
            callback_data=f"adm_bot_{b['id']}",
        )])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(
        f"🤖 <b>All Hosted Bots</b> ({len(bots)})",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


async def adm_bot_detail_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if not b:
        await query.edit_message_text("Not found")
        return
    st = b.get("status") or "?"
    text = (
        f"🤖 <b>Hosted Bot #{b['id']}</b>\n\n"
        f"Name: <b>{html.escape(str(b.get('bot_name') or ''))}</b>\n"
        f"Owner: <code>{b.get('user_id')}</code>\n"
        f"Status: <b>{st}</b>\n"
        f"File: <code>{html.escape(str(b.get('original_filename') or ''))}</code>\n"
        f"Path: <code>{html.escape(str(b.get('file_path') or '')[:80])}</code>\n"
        f"Created: {b.get('uploaded_at') or '-'}\n"
    )
    if b.get("last_error"):
        text += f"\n⚠️ {html.escape(str(b.get('last_error'))[:150])}"
    buttons = []
    if st == "running":
        buttons.append([InlineKeyboardButton("⏹ Stop", callback_data=f"adm_bot_stop_{bid}")])
    elif st in ("approved", "stopped", "error"):
        buttons.append([InlineKeyboardButton("▶️ Start", callback_data=f"adm_bot_start_{bid}")])
    buttons.append([InlineKeyboardButton("📋 Logs", callback_data=f"adm_bot_log_{bid}")])
    buttons.append([InlineKeyboardButton("🗑 Delete", callback_data=f"adm_bot_del_{bid}")])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_all_bots")])
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)


async def adm_bot_stop_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    await stop_bot_worker(bid)
    await query.answer("Stopped", show_alert=True)
    query.data = f"adm_bot_{bid}"
    await adm_bot_detail_cb(update, context)


async def adm_bot_start_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Starting...")
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    ok = await start_bot_worker(bid)
    await query.answer("Started ✅" if ok else "Failed", show_alert=True)
    query.data = f"adm_bot_{bid}"
    await adm_bot_detail_cb(update, context)


async def adm_bot_log_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    log_txt = get_bot_log(bid, 40)
    await query.edit_message_text(
        f"📋 <b>Logs #{bid}</b>\n\n<pre>{html.escape(log_txt[-3500:])}</pre>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄", callback_data=f"adm_bot_log_{bid}")],
            [InlineKeyboardButton("🔙", callback_data=f"adm_bot_{bid}")],
        ]),
    )


async def adm_bot_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "bots"):
        return
    bid = int(query.data.split("_")[-1])
    b = await get_bot(bid)
    if b:
        delete_bot_files(bid, b.get("file_path"))
    await delete_bot_record(bid)
    await query.edit_message_text(
        f"🗑 Bot #{bid} deleted.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_all_bots")]]),
    )


# ----- Plan management -----

async def _build_admin_plans_view(extra: str = "") -> tuple:
    plans = await get_all_plans(only_available=False)
    text = (extra or "") + "📦 <b>Plan Management</b>\n\n"
    buttons = []
    if not plans:
        text += "কোনো প্ল্যান নেই।\n"
    for p in plans:
        pid = p.get("id")
        name = str(p.get("name") or f"Plan #{pid}")
        status = (p.get("status") or "available").lower()
        st = "✅" if status == "available" else "⏸"
        text += (
            f"{st} <b>#{pid}</b> {html.escape(name)}\n"
            f"   {money(p.get('price') or 0)} | {p.get('duration_days') or 0}d | unlimited files\n"
        )
        buttons.append([
            InlineKeyboardButton(f"🔄 Toggle #{pid}", callback_data=f"adm_plan_edit_{pid}"),
            InlineKeyboardButton("🗑", callback_data=f"adm_plan_del_{pid}"),
        ])
    buttons.append([InlineKeyboardButton("➕ Create New Plan", callback_data="adm_plan_create")])
    buttons.append([InlineKeyboardButton("🔙 Back", callback_data="adm_back")])
    return text, InlineKeyboardMarkup(buttons)


async def adm_plans_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "plans"):
        await query.answer("No access", show_alert=True)
        return
    text, markup = await _build_admin_plans_view()
    await query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def adm_plan_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "plans"):
        return
    plan_id = int(query.data.split("_")[-1])
    await delete_plan(plan_id)
    text, markup = await _build_admin_plans_view(f"✅ Plan #{plan_id} deleted.\n\n")
    await query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def adm_plan_edit_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await has_permission(query.from_user.id, "plans"):
        await query.answer()
        return
    plan_id = int(query.data.split("_")[-1])
    plan = await get_plan(plan_id)
    if not plan:
        await query.answer("Not found", show_alert=True)
        return
    current = (plan.get("status") or "available").lower()
    new_status = "unavailable" if current == "available" else "available"
    await update_plan(plan_id, status=new_status)
    await query.answer(f"Status → {new_status}", show_alert=True)
    text, markup = await _build_admin_plans_view()
    await query.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def adm_plan_create_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "plans"):
        return ConversationHandler.END
    await query.edit_message_text(
        "➕ <b>Create Plan</b>\n\nPlan-এর <b>নাম</b> লিখুন:\nExample: <code>1 Month Starter</code>",
        parse_mode=ParseMode.HTML,
    )
    return ADM_PLAN_NAME


async def adm_plan_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["plan_name"] = update.message.text.strip()
    await update.message.reply_text("💰 <b>Price</b> (number):\nExample: <code>500</code>", parse_mode=ParseMode.HTML)
    return ADM_PLAN_PRICE


async def adm_plan_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        price = float(update.message.text.strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Valid number দিন।")
        return ADM_PLAN_PRICE
    context.user_data["plan_price"] = price
    await update.message.reply_text("⏱ <b>Duration (days)</b>:\nExample: <code>30</code>", parse_mode=ParseMode.HTML)
    return ADM_PLAN_DAYS


async def adm_plan_days(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        days = int(update.message.text.strip())
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Valid days দিন।")
        return ADM_PLAN_DAYS
    context.user_data["plan_days"] = days
    # bot_limit kept in DB for compatibility but hosting is unlimited during plan
    name = context.user_data.get("plan_name", "Plan")
    price = context.user_data.get("plan_price", 0)
    pid = await create_plan(name, price, days, bot_limit=0)
    await update.message.reply_text(
        f"✅ Plan created!\n\nID: #{pid}\nName: {html.escape(name)}\n"
        f"Price: {money(price)}\nDays: {days}\n"
        f"Host: <b>Unlimited files</b> while plan active\n"
        f"Expire হলে সব bot auto-stop।",
        parse_mode=ParseMode.HTML,
        reply_markup=await main_kb(update.effective_user.id),
    )
    for k in ("plan_name", "plan_price", "plan_days"):
        context.user_data.pop(k, None)
    return ConversationHandler.END


async def adm_plan_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Legacy state — treat as days already done; ignore limit value."""
    name = context.user_data.get("plan_name", "Plan")
    price = context.user_data.get("plan_price", 0)
    days = context.user_data.get("plan_days", 30)
    pid = await create_plan(name, price, days, bot_limit=0)
    await update.message.reply_text(
        f"✅ Plan created! #{pid} — {html.escape(name)} | {money(price)} | {days}d | unlimited",
        parse_mode=ParseMode.HTML,
        reply_markup=await main_kb(update.effective_user.id),
    )
    for k in ("plan_name", "plan_price", "plan_days"):
        context.user_data.pop(k, None)
    return ConversationHandler.END


# ----- Admin Management (multi-admin + permissions) -----

async def adm_admins_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    uid = query.from_user.id
    if not (await is_main_admin(uid) or await has_permission(uid, "admins")):
        await query.answer("Only main admin / admins permission", show_alert=True)
        return
    admins = await get_all_admins()
    text = "👑 <b>Admin Management</b>\n\n"
    buttons = []
    for a in admins:
        aid = a.get("user_id")
        main = "⭐ MAIN" if a.get("is_main") else ""
        perms = a.get("permissions") or []
        if isinstance(perms, dict):
            perms = [k for k, v in perms.items() if v]
        text += (
            f"{'⭐' if a.get('is_main') else '👤'} <code>{aid}</code> @{html.escape(str(a.get('username') or '-'))} {main}\n"
            f"   Access: <code>{', '.join(perms) if perms else 'none'}</code>\n"
        )
        if not a.get("is_main"):
            buttons.append([
                InlineKeyboardButton(f"🔑 Perms {aid}", callback_data=f"adm_aperm_{aid}"),
                InlineKeyboardButton("🗑", callback_data=f"adm_adel_{aid}"),
            ])
    buttons.append([InlineKeyboardButton("➕ Add Admin", callback_data="adm_aadd")])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_admin_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await is_main_admin(query.from_user.id) and not await has_permission(query.from_user.id, "admins"):
        return
    aid = int(query.data.split("_")[-1])
    if aid in config.ADMIN_IDS:
        await query.answer("Cannot remove main admin", show_alert=True)
        return
    ok = await remove_admin(aid)
    await query.answer("Removed" if ok else "Failed", show_alert=True)
    await adm_admins_cb(update, context)


async def adm_admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await is_main_admin(query.from_user.id) and not await has_permission(query.from_user.id, "admins"):
        return ConversationHandler.END
    await query.edit_message_text(
        "➕ <b>Add Admin</b>\n\nTelegram User ID লিখুন (numeric):\n/cancel দিয়ে বাতিল।",
        parse_mode=ParseMode.HTML,
    )
    return ADM_ADD_ADMIN_ID


async def adm_admin_add_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        aid = int(update.message.text.strip())
    except Exception:
        await update.message.reply_text("❌ Invalid ID")
        return ADM_ADD_ADMIN_ID
    if aid in config.ADMIN_IDS:
        await update.message.reply_text("এই ID ইতিমধ্যে main admin।")
        return ConversationHandler.END
    context.user_data["new_admin_id"] = aid
    # show permission toggles as text instruction
    perms_list = ", ".join(config.PERMISSIONS)
    await update.message.reply_text(
        f"User <code>{aid}</code>\n\n"
        f"Permissions দিন (comma-separated):\n"
        f"<code>{html.escape(perms_list)}</code>\n\n"
        f"Default: <code>{', '.join(config.DEFAULT_ADMIN_PERMISSIONS)}</code>\n"
        f"সব দিতে চাইলে লিখুন: <code>all</code>\n"
        f"খালি রাখলে default ব্যবহার হবে।",
        parse_mode=ParseMode.HTML,
    )
    return ADM_ADD_ADMIN_PERMS


async def adm_admin_add_perms(update: Update, context: ContextTypes.DEFAULT_TYPE):
    aid = context.user_data.get("new_admin_id")
    if not aid:
        await update.message.reply_text("Session expired")
        return ConversationHandler.END
    raw = (update.message.text or "").strip().lower()
    if raw in ("all", "*"):
        perms = list(config.PERMISSIONS)
    elif not raw:
        perms = list(config.DEFAULT_ADMIN_PERMISSIONS)
    else:
        parts = [p.strip() for p in raw.replace(" ", "").split(",") if p.strip()]
        perms = [p for p in parts if p in config.PERMISSIONS]
        if not perms:
            perms = list(config.DEFAULT_ADMIN_PERMISSIONS)
    await add_admin(aid, permissions=perms, added_by=update.effective_user.id)
    await update.message.reply_text(
        f"✅ Admin added: <code>{aid}</code>\nPermissions: <code>{', '.join(perms)}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=await main_kb(update.effective_user.id),
    )
    context.user_data.pop("new_admin_id", None)
    return ConversationHandler.END


async def adm_admin_perms_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Toggle individual permissions via inline buttons."""
    query = update.callback_query
    await query.answer()
    if not await is_main_admin(query.from_user.id) and not await has_permission(query.from_user.id, "admins"):
        return
    aid = int(query.data.split("_")[-1])
    if aid in config.ADMIN_IDS:
        await query.answer("Main admin has full access", show_alert=True)
        return
    current = await get_admin_permissions(aid)
    text = (
        f"🔑 <b>Permissions for</b> <code>{aid}</code>\n\n"
        f"Tap to toggle:\n"
    )
    buttons = []
    row = []
    for p in config.PERMISSIONS:
        on = p in current
        label = f"{'✅' if on else '⬜'} {p}"
        row.append(InlineKeyboardButton(label, callback_data=f"adm_atog_{aid}_{p}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("🔙 Admins", callback_data="adm_admins")])
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_admin_toggle_perm_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await is_main_admin(query.from_user.id) and not await has_permission(query.from_user.id, "admins"):
        return
    # adm_atog_{aid}_{perm}
    parts = query.data.split("_")
    # adm atog AID PERM  → indices vary; perm may have no underscore
    try:
        rest = query.data[len("adm_atog_"):]
        aid_str, perm = rest.split("_", 1)
        aid = int(aid_str)
    except Exception:
        return
    current = set(await get_admin_permissions(aid))
    if perm in current:
        current.discard(perm)
    else:
        current.add(perm)
    await set_admin_permissions(aid, list(current))
    query.data = f"adm_aperm_{aid}"
    await adm_admin_perms_cb(update, context)


# ----- Set balance -----

async def adm_set_bal_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return ConversationHandler.END
    await query.edit_message_text("User ID লিখুন:")
    return ADMIN_SET_BAL_ID


async def adm_set_bal_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data["set_bal_uid"] = int(update.message.text.strip())
        await update.message.reply_text("নতুন balance লিখুন:")
        return ADMIN_SET_BAL_AMT
    except Exception:
        await update.message.reply_text("❌ Invalid ID")
        return ConversationHandler.END


async def adm_set_bal_amt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        amt = float(update.message.text.strip())
        uid = context.user_data.get("set_bal_uid")
        await add_user(uid)
        await set_balance(uid, amt)
        await update.message.reply_text(f"✅ User {uid} balance = {money(amt)}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")
    return ConversationHandler.END


# ----- Users mgmt (simplified) -----

async def adm_users_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return
    users = await get_all_users()
    text = f"👥 <b>Users</b> ({len(users)})\n\n"
    buttons = [[InlineKeyboardButton("🔍 Search User ID", callback_data="adm_users_search")]]
    for u in users[:15]:
        uid = u.get("user_id")
        bal = u.get("balance") or 0
        blocked = "🚫" if u.get("blocked") else "✅"
        text += f"{blocked} <code>{uid}</code> @{html.escape(str(u.get('username') or '-'))} — {money(bal)}\n"
        buttons.append([InlineKeyboardButton(f"👤 {uid}", callback_data=f"adm_user_{uid}")])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_user_detail_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return
    uid = int(query.data.split("_")[-1])
    u = await get_user(uid)
    if not u:
        await query.edit_message_text("Not found")
        return
    blocked = bool(u.get("blocked"))
    text = (
        f"👤 <b>User #{uid}</b>\n\n"
        f"Username: @{html.escape(str(u.get('username') or '-'))}\n"
        f"Name: {html.escape(str(u.get('first_name') or '-'))}\n"
        f"Balance: <b>{money(u.get('balance') or 0)}</b>\n"
        f"Blocked: {'Yes 🚫' if blocked else 'No ✅'}\n"
    )
    buttons = [
        [
            InlineKeyboardButton("💰 Edit Balance", callback_data=f"adm_user_bal_{uid}"),
            InlineKeyboardButton("🚫 Unblock" if blocked else "🚫 Block", callback_data=f"adm_user_block_{uid}"),
        ],
        [InlineKeyboardButton("🗑 Delete User", callback_data=f"adm_user_del_{uid}")],
        [InlineKeyboardButton("🔙", callback_data="adm_users")],
    ]
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_user_block_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return
    uid = int(query.data.split("_")[-1])
    u = await get_user(uid)
    if not u:
        return
    await block_user(uid, not bool(u.get("blocked")))
    query.data = f"adm_user_{uid}"
    await adm_user_detail_cb(update, context)


async def adm_user_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return
    uid = int(query.data.split("_")[-1])
    await delete_user(uid)
    await query.edit_message_text(
        f"✅ User {uid} deleted.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_users")]]),
    )


async def adm_user_bal_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return ConversationHandler.END
    uid = int(query.data.split("_")[-1])
    context.user_data["edit_user_id"] = uid
    await query.edit_message_text(f"User <code>{uid}</code> এর নতুন balance:", parse_mode=ParseMode.HTML)
    return ADMIN_USER_EDIT_BAL


async def adm_user_edit_bal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        amt = float(update.message.text.strip())
        uid = context.user_data.get("edit_user_id")
        await update_user(uid, balance=amt)
        await update.message.reply_text(f"✅ User {uid} balance = {money(amt)}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")
    return ConversationHandler.END


async def adm_users_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "users"):
        return ConversationHandler.END
    await query.edit_message_text("🔍 User ID লিখুন:")
    return ADMIN_USER_SEARCH


async def adm_users_search_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        uid = int(update.message.text.strip())
    except Exception:
        await update.message.reply_text("❌ Invalid ID")
        return ADMIN_USER_SEARCH
    u = await get_user(uid)
    if not u:
        await update.message.reply_text(f"❌ User {uid} not found.")
        return ConversationHandler.END
    blocked = bool(u.get("blocked"))
    text = (
        f"👤 <b>User #{uid}</b>\n"
        f"@{html.escape(str(u.get('username') or '-'))}\n"
        f"Balance: {money(u.get('balance') or 0)}\n"
        f"Blocked: {'Yes' if blocked else 'No'}"
    )
    buttons = [
        [InlineKeyboardButton("💰 Edit Balance", callback_data=f"adm_user_bal_{uid}")],
        [InlineKeyboardButton("🔙 Users", callback_data="adm_users")],
    ]
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))
    return ConversationHandler.END


# ----- Broadcast -----

async def adm_broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "broadcast"):
        return ConversationHandler.END
    users = await get_all_users()
    await query.edit_message_text(
        f"📢 <b>Broadcast</b> ({len(users)} users)\n\nমেসেজ লিখুন (HTML চলবে)।\n/cancel বাতিল।",
        parse_mode=ParseMode.HTML,
    )
    return ADMIN_BROADCAST


async def adm_broadcast_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await has_permission(update.effective_user.id, "broadcast"):
        return ConversationHandler.END
    text = (update.message.text or "").strip()
    if not text or text.startswith("/"):
        await update.message.reply_text("❌ Valid message লিখুন।")
        return ADMIN_BROADCAST
    users = await get_all_users()
    status = await update.message.reply_text(f"⏳ 0/{len(users)}")
    ok = fail = 0
    for i, u in enumerate(users, 1):
        try:
            uid = int(u.get("user_id") or 0)
            if not uid or u.get("blocked"):
                continue
            await context.bot.send_message(uid, f"📢 <b>Announcement</b>\n\n{text}", parse_mode=ParseMode.HTML)
            ok += 1
        except Exception:
            fail += 1
        if i % 25 == 0:
            try:
                await status.edit_text(f"⏳ {i}/{len(users)} ✅{ok} ❌{fail}")
            except Exception:
                pass
            await asyncio.sleep(0.3)
        else:
            await asyncio.sleep(0.05)
    await status.edit_text(f"✅ Broadcast done — ok={ok} fail={fail}")
    return ConversationHandler.END


# ----- Support -----

async def support_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await add_user(user.id, user.username, user.first_name)
    if not await is_support_enabled():
        await update.message.reply_text("🛟 Support এখন বন্ধ।", reply_markup=await main_kb(update.effective_user.id))
        return ConversationHandler.END
    await update.message.reply_text(
        "🛟 <b>Support</b>\n\nসমস্যা / প্রশ্ন লিখে পাঠান।\n/cancel বাতিল।",
        parse_mode=ParseMode.HTML,
    )
    return USER_SUPPORT_MSG


async def support_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip()
    if not text or text.startswith("/"):
        await update.message.reply_text("❌ মেসেজ লিখুন।")
        return USER_SUPPORT_MSG
    if not await is_support_enabled():
        await update.message.reply_text("Support বন্ধ।", reply_markup=await main_kb(update.effective_user.id))
        return ConversationHandler.END
    tid = await create_support_ticket(user.id, user.username or "", user.first_name or "", text)
    notify = (
        f"🛟 <b>New Support #{tid}</b>\n"
        f"User: <code>{user.id}</code> @{html.escape(user.username or '-')}\n"
        f"{html.escape(text[:600])}"
    )
    for aid in config.ADMIN_IDS:
        try:
            await context.bot.send_message(aid, notify, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    await update.message.reply_text(
        f"✅ Support #{tid} সাবমিট হয়েছে।",
        parse_mode=ParseMode.HTML,
        reply_markup=await main_kb(update.effective_user.id),
    )
    return ConversationHandler.END


async def adm_support_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return
    enabled = await is_support_enabled()
    open_t = await get_support_tickets(status="open", limit=30)
    toggle = "🔴 Disable" if enabled else "🟢 Enable"
    text = f"🛟 <b>Support</b>\nStatus: {'ON' if enabled else 'OFF'}\nOpen: {len(open_t)}"
    buttons = [
        [InlineKeyboardButton("📥 Open Requests", callback_data="adm_sup_list")],
        [InlineKeyboardButton(toggle, callback_data="adm_sup_toggle")],
        [InlineKeyboardButton("🔙", callback_data="adm_back")],
    ]
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_sup_toggle_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return
    enabled = await is_support_enabled()
    await set_support_enabled(not enabled)
    await adm_support_cb(update, context)


async def adm_sup_list_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return
    rows = await get_support_tickets(status="open", limit=40)
    if not rows:
        await query.edit_message_text(
            "No open tickets.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="adm_support")]]),
        )
        return
    buttons = []
    for r in rows:
        preview = (r.get("message") or "")[:25].replace("\n", " ")
        buttons.append([InlineKeyboardButton(
            f"#{r['id']} | {r.get('user_id')} | {preview}",
            callback_data=f"adm_sup_{r['id']}",
        )])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_support")])
    await query.edit_message_text(f"📥 Open Support ({len(rows)})", reply_markup=InlineKeyboardMarkup(buttons))


async def adm_sup_view_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return
    tid = int(query.data.split("_")[-1])
    r = await get_support_ticket(tid)
    if not r:
        await query.edit_message_text("Not found")
        return
    text = (
        f"🛟 <b>Support #{r['id']}</b>\n"
        f"User: <code>{r.get('user_id')}</code>\n"
        f"Status: {r.get('status')}\n\n"
        f"<b>Message:</b>\n{html.escape(str(r.get('message') or ''))}"
    )
    buttons = []
    if r.get("status") == "open":
        buttons.append([
            InlineKeyboardButton("💬 Reply", callback_data=f"adm_sup_reply_{tid}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"adm_sup_rej_{tid}"),
        ])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_sup_list")])
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_sup_reject_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return
    tid = int(query.data.split("_")[-1])
    r = await get_support_ticket(tid)
    ok = await reject_support_ticket(tid, query.from_user.id)
    if ok and r:
        try:
            await context.bot.send_message(int(r["user_id"]), f"❌ Support #{tid} rejected.")
        except Exception:
            pass
    await adm_sup_list_cb(update, context)


async def adm_sup_reply_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "support"):
        return ConversationHandler.END
    tid = int(query.data.split("_")[-1])
    context.user_data["sup_reply_tid"] = tid
    await query.edit_message_text(f"💬 Support #{tid} এ রিপ্লাই লিখুন:")
    return ADMIN_SUPPORT_REPLY


async def adm_sup_reply_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await has_permission(update.effective_user.id, "support"):
        return ConversationHandler.END
    tid = context.user_data.get("sup_reply_tid")
    reply = (update.message.text or "").strip()
    if not tid or not reply:
        await update.message.reply_text("❌ Session / empty")
        return ConversationHandler.END
    r = await get_support_ticket(int(tid))
    ok = await reply_support_ticket(int(tid), update.effective_user.id, reply)
    if ok and r:
        try:
            await context.bot.send_message(
                int(r["user_id"]),
                f"💬 <b>Support Reply #{tid}</b>\n\n{html.escape(reply)}",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        await update.message.reply_text(f"✅ Reply sent (#{tid})", reply_markup=await main_kb(update.effective_user.id))
    else:
        await update.message.reply_text("❌ Failed")
    context.user_data.pop("sup_reply_tid", None)
    return ConversationHandler.END


# ----- Firebase simple browser -----

async def adm_fb_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not await has_permission(query.from_user.id, "firebase"):
        await query.answer("No access", show_alert=True)
        return
    buttons = [
        [InlineKeyboardButton("📥 Download platform snapshot", callback_data="adm_fb_dl")],
        [InlineKeyboardButton("🔙", callback_data="adm_back")],
    ]
    await query.edit_message_text(
        "🔥 <b>Firebase Management</b>\n\n"
        "Full path browser / edit এর জন্য production এ extended tools যোগ করা যায়।\n"
        "এখানে snapshot download পাওয়া যাবে।",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def adm_fb_dl_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Preparing…")
    if not await has_permission(query.from_user.id, "firebase"):
        return
    data = await get_platform_snapshot()
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "type": "platform_snapshot",
        "data": data,
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    bio = io.BytesIO(raw)
    bio.name = f"platform_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json"
    await context.bot.send_document(chat_id=query.from_user.id, document=bio, caption="📥 Platform snapshot")


# ====================== PAYMENT METHODS (ADMIN) ======================

async def adm_payments_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not (await has_permission(query.from_user.id, "payments") or await has_permission(query.from_user.id, "deposits")):
        await query.answer("No access", show_alert=True)
        return
    methods = await get_payment_methods(only_enabled=False)
    text = "💳 <b>Payment Method Management</b>\n\n"
    buttons = []
    if not methods:
        text += "কোনো method নেই। ➕ Add করুন।\n"
    for m in methods:
        en = m.get("enabled", True)
        icon = "✅" if en else "⏸"
        text += (
            f"{icon} <b>#{m.get('id')}</b> {html.escape(str(m.get('name') or ''))}\n"
            f"   <code>{html.escape(str(m.get('number') or ''))}</code>\n"
        )
        buttons.append([
            InlineKeyboardButton(f"🔄 Toggle #{m.get('id')}", callback_data=f"adm_pay_tog_{m.get('id')}"),
            InlineKeyboardButton("🗑", callback_data=f"adm_pay_del_{m.get('id')}"),
        ])
    buttons.append([InlineKeyboardButton("➕ Add Payment Method", callback_data="adm_pay_add")])
    buttons.append([InlineKeyboardButton("🔙", callback_data="adm_back")])
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_pay_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not (await has_permission(query.from_user.id, "payments") or await has_permission(query.from_user.id, "deposits")):
        return ConversationHandler.END
    await query.edit_message_text(
        "➕ <b>Add Payment Method</b>\n\n"
        "Method-এর <b>নাম</b> লিখুন:\n"
        "Example: <code>bKash</code> / <code>Nagad</code> / <code>Rocket</code>",
        parse_mode=ParseMode.HTML,
    )
    return PAY_NAME


async def adm_pay_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = (update.message.text or "").strip()
    if len(name) < 2:
        await update.message.reply_text("❌ Valid name দিন।")
        return PAY_NAME
    context.user_data["pay_name"] = name
    await update.message.reply_text(
        f"Name: <b>{html.escape(name)}</b>\n\n"
        f"এখন <b>Number / Account / Address</b> দিন:\n"
        f"Example: <code>017XXXXXXXX</code>",
        parse_mode=ParseMode.HTML,
    )
    return PAY_NUMBER


async def adm_pay_number(update: Update, context: ContextTypes.DEFAULT_TYPE):
    number = (update.message.text or "").strip()
    name = context.user_data.get("pay_name") or "Pay"
    if len(number) < 3:
        await update.message.reply_text("❌ Valid number দিন।")
        return PAY_NUMBER
    pid = await add_payment_method(name, number)
    await update.message.reply_text(
        f"✅ Payment method added!\n\n"
        f"#{pid} <b>{html.escape(name)}</b>: <code>{html.escape(number)}</code>\n\n"
        f"এখন Deposit পেজে button দেখাবে।",
        parse_mode=ParseMode.HTML,
        reply_markup=await main_kb(update.effective_user.id),
    )
    context.user_data.pop("pay_name", None)
    return ConversationHandler.END


async def adm_pay_toggle_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not (await has_permission(query.from_user.id, "payments") or await has_permission(query.from_user.id, "deposits")):
        return
    pid = int(query.data.split("_")[-1])
    m = await get_payment_method(pid)
    if not m:
        await query.answer("Not found", show_alert=True)
        return
    new_en = not bool(m.get("enabled", True))
    await update_payment_method(pid, enabled=new_en)
    await query.answer("Enabled" if new_en else "Disabled", show_alert=True)
    await adm_payments_cb(update, context)


async def adm_pay_del_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not (await has_permission(query.from_user.id, "payments") or await has_permission(query.from_user.id, "deposits")):
        return
    pid = int(query.data.split("_")[-1])
    await delete_payment_method(pid)
    await query.answer("Deleted", show_alert=True)
    await adm_payments_cb(update, context)


# ====================== CANCEL ======================

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("বাতিল।", reply_markup=await main_kb(update.effective_user.id))
    return ConversationHandler.END


# ====================== TEXT ROUTER ======================

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    user_id = update.effective_user.id
    if re.search(r"(?i)(Balance|ব্যালেন্স)", text):
        await balance_cmd(update, context)
    elif re.search(r"(?i)(Deposit|ডিপোজিট)", text):
        await deposit_cmd(update, context)
    elif re.search(r"(?i)(Upload Bot|আপলোড)", text):
        # start upload conversation via redirect — user should use button entry
        return await upload_start(update, context)
    elif re.search(r"(?i)(My Bots|মাই বট)", text):
        await my_bots_cmd(update, context)
    elif re.search(r"(?i)(Help|হেল্প|সাহায্য)", text):
        await help_cmd(update, context)
    elif re.search(r"(?i)(Plans|প্ল্যান|📦)", text):
        await plans_cmd(update, context)
    elif re.search(r"(?i)(Support|সাপোর্ট)", text):
        return  # handled by conv entry
    elif re.search(r"(?i)(Admin Panel|অ্যাডমিন)", text) and await is_admin(user_id):
        await admin_cmd(update, context)
    else:
        await update.message.reply_text(
            "মেনু থেকে অপশন বেছে নিন।",
            reply_markup=await main_kb(user_id),
        )


# ====================== MAIN ======================

def main():
    token = (config.BOT_TOKEN or "").strip()
    if not token or ":" not in token or token.startswith("YOUR_"):
        logger.error("BOT_TOKEN missing — edit config.py")
        raise SystemExit("BOT_TOKEN required")

    ensure_dirs()

    app = (
        Application.builder()
        .token(token)
        .concurrent_updates(False)
        .build()
    )

    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(dep_start_cb, pattern="^dep_start$"),
            CallbackQueryHandler(dep_method_pick_cb, pattern=r"^dep_m_\d+$"),
            MessageHandler(filters.Regex(r"(?i)^.*(Upload Bot|আপলোড).*$"), upload_start),
            CommandHandler("upload", upload_start),
            CallbackQueryHandler(adm_set_bal_start, pattern="^adm_set_bal$"),
            CallbackQueryHandler(adm_broadcast_start, pattern="^adm_broadcast$"),
            CallbackQueryHandler(adm_sup_reply_start, pattern=r"^adm_sup_reply_\d+$"),
            CallbackQueryHandler(adm_plan_create_cb, pattern="^adm_plan_create$"),
            CallbackQueryHandler(adm_users_search_start, pattern="^adm_users_search$"),
            CallbackQueryHandler(adm_user_bal_start, pattern=r"^adm_user_bal_\d+$"),
            CallbackQueryHandler(adm_admin_add_start, pattern="^adm_aadd$"),
            CallbackQueryHandler(adm_pay_add_start, pattern="^adm_pay_add$"),
            MessageHandler(filters.Regex(r"(?i)^.*(Support|সাপোর্ট).*$"), support_cmd),
        ],
        states={
            DEP_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, dep_amount)],
            DEP_METHOD: [MessageHandler(filters.TEXT & ~filters.COMMAND, dep_method)],
            DEP_TX: [MessageHandler(filters.TEXT & ~filters.COMMAND, dep_tx)],
            UPLOAD_FILE: [
                MessageHandler(filters.Document.ALL, receive_file),
                CommandHandler("cancel", cancel),
            ],
            WAITING_BOT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_bot_name)],
            ADMIN_SET_BAL_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_set_bal_id)],
            ADMIN_SET_BAL_AMT: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_set_bal_amt)],
            ADM_PLAN_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_plan_name)],
            ADM_PLAN_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_plan_price)],
            ADM_PLAN_DAYS: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_plan_days)],
            ADM_PLAN_LIMIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_plan_limit)],
            ADMIN_BROADCAST: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_broadcast_text)],
            USER_SUPPORT_MSG: [MessageHandler(filters.TEXT & ~filters.COMMAND, support_msg)],
            ADMIN_SUPPORT_REPLY: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_sup_reply_text)],
            ADMIN_USER_SEARCH: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_users_search_id)],
            ADMIN_USER_EDIT_BAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_user_edit_bal)],
            ADM_ADD_ADMIN_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_admin_add_id)],
            ADM_ADD_ADMIN_PERMS: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_admin_add_perms)],
            PAY_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_pay_name)],
            PAY_NUMBER: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_pay_number)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(conv)

    app.add_handler(MessageHandler(filters.Regex(r"(?i)^.*(Balance|ব্যালেন্স).*$"), balance_cmd))
    app.add_handler(MessageHandler(filters.Regex(r"(?i)^.*(Deposit|ডিপোজিট).*$"), deposit_cmd))
    app.add_handler(MessageHandler(filters.Regex(r"(?i)^.*(My Bots|মাই বট).*$"), my_bots_cmd))
    app.add_handler(MessageHandler(filters.Regex(r"(?i)^.*(Help|হেল্প|সাহায্য).*$"), help_cmd))
    app.add_handler(MessageHandler(filters.Regex(r"(?i)^.*(📦\s*Plans|Plans|প্ল্যান).*$"), plans_cmd))

    # plans
    app.add_handler(CallbackQueryHandler(buy_plan_cb, pattern=r"^buy_plan_\d+$"))
    app.add_handler(CallbackQueryHandler(confirm_plan_cb, pattern=r"^confirm_plan_\d+$"))
    app.add_handler(CallbackQueryHandler(plans_back_cb, pattern="^plans_back$"))
    app.add_handler(CallbackQueryHandler(adm_plans_cb, pattern="^adm_plans$"))
    app.add_handler(CallbackQueryHandler(adm_plan_del_cb, pattern=r"^adm_plan_del_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_plan_edit_cb, pattern=r"^adm_plan_edit_\d+$"))

    # my bots
    app.add_handler(CallbackQueryHandler(mybot_detail_cb, pattern=r"^mybot_\d+$"))
    app.add_handler(CallbackQueryHandler(mybots_list_cb, pattern="^mybots_list$"))
    app.add_handler(CallbackQueryHandler(mybot_stop_cb, pattern=r"^mybot_stop_\d+$"))
    app.add_handler(CallbackQueryHandler(mybot_start_cb, pattern=r"^mybot_start_\d+$"))
    app.add_handler(CallbackQueryHandler(mybot_del_cb, pattern=r"^mybot_del_\d+$"))
    app.add_handler(CallbackQueryHandler(mybot_log_cb, pattern=r"^mybot_log_\d+$"))

    # deposits
    app.add_handler(CallbackQueryHandler(adm_deposits_cb, pattern="^adm_deposits$"))
    app.add_handler(CallbackQueryHandler(adm_dep_view_cb, pattern=r"^adm_dep_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_dep_approve_cb, pattern=r"^adm_depok_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_dep_reject_cb, pattern=r"^adm_deprej_\d+$"))

    # bots admin
    app.add_handler(CallbackQueryHandler(adm_pending_bots_cb, pattern="^adm_pending_bots$"))
    app.add_handler(CallbackQueryHandler(adm_pbot_view_cb, pattern=r"^adm_pbot_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_approve_cb, pattern=r"^adm_botok_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_reject_cb, pattern=r"^adm_botrej_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_all_bots_cb, pattern="^adm_all_bots$"))
    app.add_handler(CallbackQueryHandler(adm_bot_detail_cb, pattern=r"^adm_bot_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_stop_cb, pattern=r"^adm_bot_stop_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_start_cb, pattern=r"^adm_bot_start_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_del_cb, pattern=r"^adm_bot_del_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_bot_log_cb, pattern=r"^adm_bot_log_\d+$"))

    # users
    app.add_handler(CallbackQueryHandler(adm_users_cb, pattern="^adm_users$"))
    app.add_handler(CallbackQueryHandler(adm_user_detail_cb, pattern=r"^adm_user_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_user_block_cb, pattern=r"^adm_user_block_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_user_del_cb, pattern=r"^adm_user_del_\d+$"))

    # admins
    app.add_handler(CallbackQueryHandler(adm_admins_cb, pattern="^adm_admins$"))
    app.add_handler(CallbackQueryHandler(adm_admin_del_cb, pattern=r"^adm_adel_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_admin_perms_cb, pattern=r"^adm_aperm_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_admin_toggle_perm_cb, pattern=r"^adm_atog_\d+_"))

    # support / stats / fb / nav
    app.add_handler(CallbackQueryHandler(adm_support_cb, pattern="^adm_support$"))
    app.add_handler(CallbackQueryHandler(adm_sup_toggle_cb, pattern="^adm_sup_toggle$"))
    app.add_handler(CallbackQueryHandler(adm_sup_list_cb, pattern="^adm_sup_list$"))
    app.add_handler(CallbackQueryHandler(adm_sup_view_cb, pattern=r"^adm_sup_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_sup_reject_cb, pattern=r"^adm_sup_rej_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_stats_cb, pattern="^adm_stats$"))
    app.add_handler(CallbackQueryHandler(adm_fb_cb, pattern="^adm_fb$"))
    app.add_handler(CallbackQueryHandler(adm_fb_dl_cb, pattern="^adm_fb_dl$"))
    # payment methods
    app.add_handler(CallbackQueryHandler(adm_payments_cb, pattern="^adm_payments$"))
    app.add_handler(CallbackQueryHandler(adm_pay_toggle_cb, pattern=r"^adm_pay_tog_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_pay_del_cb, pattern=r"^adm_pay_del_\d+$"))
    app.add_handler(CallbackQueryHandler(adm_back_cb, pattern="^adm_back$"))
    app.add_handler(CallbackQueryHandler(adm_close_cb, pattern="^adm_close$"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    async def post_init(application: Application):
        try:
            await application.bot.delete_webhook(drop_pending_updates=True)
            me = await application.bot.get_me()
            logger.info(f"Host bot online as @{me.username} (id={me.id})")
        except Exception as e:
            logger.error(f"getMe failed: {e}")
        try:
            await init_db()
        except Exception as e:
            logger.error(f"init_db: {e}", exc_info=True)
        try:
            expired = await get_expired_active_plans()
            if expired:
                for row in expired:
                    try:
                        await stop_user_bots(int(row.get("user_id") or 0))
                    except Exception:
                        pass
                logger.info(f"Expired {len(expired)} plan(s) — bots stopped")
        except Exception as e:
            logger.error(f"expire plans: {e}")
        try:
            started = await start_all_workers()
            logger.info(f"Auto-started {started} hosted bot process(es)")
        except Exception as e:
            logger.error(f"workers: {e}")
        logger.info("Host bot ready.")

    async def post_shutdown(application: Application):
        try:
            await stop_all_workers()
        except Exception:
            pass

    app.post_init = post_init
    app.post_shutdown = post_shutdown
    logger.info("Starting host bot polling...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True, close_loop=False)


if __name__ == "__main__":
    main()
