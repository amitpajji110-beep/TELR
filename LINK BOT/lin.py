import csv
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, date
from typing import List

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)

from config import BOT_TOKEN, OWNER_ID, EMPLOYEES_CSV

# =========================
# Settings
# =========================
DATA_DIR = "data"
ADMINS_CSV = os.path.join(DATA_DIR, "admins.csv")

MAX_LINKS_PER_USER = 75
LINK_EXPIRE_SECONDS = 5 * 60

# Employee UI rules
REQUEST_COOLDOWN_SECONDS = 60          # link aane ke 1 min baad REQUEST button allow
CANCEL_ACTIVE_SECONDS = 5 * 60         # 5 min: Cancel + Expire(Remove) button available

# =========================
# Global Link Pool (FIFO)
# =========================
link_pool: List[str] = []  # owner + admins sab links yahi aayenge

# =========================
# Helpers (paths)
# =========================
def ensure_dir(path: str):
    # empty string ho to Windows me os.makedirs('') crash karta hai [web:122]
    if not path:
        return
    os.makedirs(path, exist_ok=True)  # [web:124]

def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def sheet_date_str(d: date | None = None) -> str:
    if d is None:
        d = date.today()
    return d.strftime("%Y-%m-%d")

def parse_ddmmyy(s: str) -> date:
    return datetime.strptime(s, "%d/%m/%y").date()

# =========================
# Daily CSV
# =========================
def daily_csv_path(d: date | None = None) -> str:
    ensure_dir(DATA_DIR)
    return os.path.join(DATA_DIR, f"{sheet_date_str(d)}.csv")

DAILY_HEADERS = [
    "date", "employee_name", "employee_id", "link", "status",
    "sent_time", "expiry_time", "done_time", "cancelled_time",
    "expired_time", "note"
]

def ensure_daily_csv(d: date | None = None) -> str:
    path = daily_csv_path(d)
    if not os.path.exists(path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(DAILY_HEADERS)
    return path

def append_daily_row(employee_name: str, employee_id: int, link: str, status: str,
                     sent_time: str = "", expiry_time: str = "",
                     done_time: str = "", cancelled_time: str = "",
                     expired_time: str = "", note: str = ""):
    path = ensure_daily_csv()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            sheet_date_str(), employee_name, employee_id, link, status,
            sent_time, expiry_time, done_time, cancelled_time, expired_time, note
        ])

# =========================
# Employees CSV
# =========================
def ensure_employees_csv():
    ensure_dir(DATA_DIR)
    if not os.path.exists(EMPLOYEES_CSV):
        with open(EMPLOYEES_CSV, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["name", "telegram_id", "status"])

def load_employees() -> dict[int, str]:
    ensure_employees_csv()
    employees: dict[int, str] = {}
    try:
        with open(EMPLOYEES_CSV, "r", encoding="utf-8") as f:
            r = csv.DictReader(f)
            for row in r:
                if row.get("status", "active") == "active":
                    employees[int(row["telegram_id"])] = row["name"]
    except:
        pass
    return employees

def save_employees(employees: dict[int, str]):
    ensure_employees_csv()
    with open(EMPLOYEES_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "telegram_id", "status"])
        for tid, name in employees.items():
            w.writerow([name, tid, "active"])

# =========================
# Admins CSV (Owner-approved)
# =========================
def ensure_admins_csv():
    ensure_dir(DATA_DIR)
    if not os.path.exists(ADMINS_CSV):
        with open(ADMINS_CSV, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["name", "telegram_id", "status"])

def load_admins() -> dict[int, str]:
    ensure_admins_csv()
    admins: dict[int, str] = {}
    try:
        with open(ADMINS_CSV, "r", encoding="utf-8") as f:
            r = csv.DictReader(f)
            for row in r:
                if row.get("status", "active") == "active":
                    admins[int(row["telegram_id"])] = row["name"]
    except:
        pass
    return admins

def save_admins(admins: dict[int, str]):
    ensure_admins_csv()
    with open(ADMINS_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "telegram_id", "status"])
        for tid, name in admins.items():
            w.writerow([name, tid, "active"])

def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID

def is_admin(user_id: int) -> bool:
    return is_owner(user_id) or (user_id in load_admins())

# =========================
# State
# =========================
@dataclass
class PendingLink:
    link: str
    sent_time: datetime
    expiry_time: datetime
    request_after: datetime          # 1 min after link sent (for REQUEST)
    actions_until: datetime          # 5 min window for Cancel/Expire buttons

pending_by_user: dict[int, PendingLink] = {}
stats_by_user: dict[int, dict[str, int]] = {}

def get_stats(user_id: int) -> dict[str, int]:
    if user_id not in stats_by_user:
        stats_by_user[user_id] = {"sent": 0, "copied": 0, "cancelled": 0, "expired": 0}
    return stats_by_user[user_id]

def employee_name(user_id: int) -> str:
    return load_employees().get(user_id, "Unknown")

# =========================
# Keyboards (New flow)
# =========================
def build_employee_keyboard(user_id: int) -> InlineKeyboardMarkup:
    pl = pending_by_user.get(user_id)
    btns: list[list[InlineKeyboardButton]] = []

    # No active link -> just request
    if not pl:
        btns.append([InlineKeyboardButton("➡️ REQUEST LINK", callback_data="request_link")])
        return InlineKeyboardMarkup(btns)

    # Active link -> show COPY + Cancel + Expire(Remove)
    btns.append([InlineKeyboardButton("📋 COPY LINK", callback_data="copy_link")])

    if datetime.now() <= pl.actions_until:
        btns.append([
            InlineKeyboardButton("❌ Cancel", callback_data="cancel_link"),
            InlineKeyboardButton("🗑 Expire/Remove", callback_data="expire_manual"),
        ])
    else:
        btns.append([
            InlineKeyboardButton("❌ Cancel expired", callback_data="noop"),
            InlineKeyboardButton("🗑 Expire expired", callback_data="noop"),
        ])

    # REQUEST button only after 1 minute
    if datetime.now() < pl.request_after:
        btns.append([InlineKeyboardButton("➡️ REQUEST (wait 1 min)", callback_data="noop")])
    else:
        btns.append([InlineKeyboardButton("➡️ REQUEST LINK", callback_data="request_link")])

    return InlineKeyboardMarkup(btns)

async def send_employee_panel(context: ContextTypes.DEFAULT_TYPE, user_id: int):
    stats = get_stats(user_id)
    if stats["sent"] >= MAX_LINKS_PER_USER:
        await context.bot.send_message(
            chat_id=user_id,
            text="🎉 Congrats! 75 links complete! Kal milte hain 🎯"
        )
        return

    pl = pending_by_user.get(user_id)
    if pl:
        left = int((pl.expiry_time - datetime.now()).total_seconds())
        if left < 0:
            left = 0
        allow_in = int((pl.request_after - datetime.now()).total_seconds())
        if allow_in < 0:
            allow_in = 0
        text = (
            f"🔗 Active Link:\n<code>{pl.link}</code>\n\n"
            f"⏳ Expire in: {left}s\n"
            f"🕒 REQUEST in: {allow_in}s\n"
            f"📊 {stats['sent']}/{MAX_LINKS_PER_USER} | Copied: {stats['copied']}"
        )
    else:
        text = (
            f"✅ Ready!\n"
            f"REQUEST LINK dabao\n\n"
            f"📊 {stats['sent']}/{MAX_LINKS_PER_USER}"
        )

    await context.bot.send_message(
        chat_id=user_id,
        text=text,
        reply_markup=build_employee_keyboard(user_id),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )

# =========================
# Commands
# =========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ensure_daily_csv()
    ensure_employees_csv()
    ensure_admins_csv()

    user_id = update.effective_user.id
    first = update.effective_user.first_name or "User"

    # Owner/Admin panel
    if is_admin(user_id):
        emp = load_employees()
        adm = load_admins()
        await update.message.reply_text(
            f"👑 Admin/Owner Panel\n\n"
            f"👥 Employees: {len(emp)}\n"
            f"🛡 Admins: {len(adm)}\n"
            f"📦 Pool: {len(link_pool)} links\n\n"
            "📋 Commands:\n"
            "/totallinksend - Stats\n"
            "/remove <name>\n"
            "/sheet 16/10/25\n"
            "/adminlist\n\n"
            "💡 Send HTTP links → POOL!"
        )
        return

    # Employee panel
    emp = load_employees()
    if user_id in emp:
        await update.message.reply_text("👋 Welcome back!")
        await send_employee_panel(context, user_id)
        return

    # New employee approval -> owner
    keyboard = [[
        InlineKeyboardButton("✅ Accept", callback_data=f"req_emp_accept|{user_id}|{first}"),
        InlineKeyboardButton("❌ Reject", callback_data=f"req_emp_reject|{user_id}|{first}")
    ]]
    await context.bot.send_message(
        chat_id=OWNER_ID,
        text=f"🔔 New EMPLOYEE: {first} (ID: {user_id})",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    await update.message.reply_text("🔄 Owner approval pending...")

async def admin_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    uid = user.id
    name = user.first_name or "User"

    if is_admin(uid):
        return await update.message.reply_text("✅ Aap already admin/owner ho.")

    kb = [[
        InlineKeyboardButton("✅ Make Admin", callback_data=f"req_admin_accept|{uid}|{name}"),
        InlineKeyboardButton("❌ Reject", callback_data=f"req_admin_reject|{uid}|{name}")
    ]]
    await context.bot.send_message(
        chat_id=OWNER_ID,
        text=f"🆕 Admin request: {name} (ID: {uid})",
        reply_markup=InlineKeyboardMarkup(kb),
    )
    await update.message.reply_text("🔄 Admin request owner ko bhej di. Approval ka wait karo.")

async def admin_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("❌ Owner/Admin only!")

    admins = load_admins()
    text = "👑 Admins List\n\n"
    text += f"OWNER: {OWNER_ID}\n"
    for uid, nm in admins.items():
        text += f"- {nm} (ID: {uid})\n"
    await update.message.reply_text(text)

async def totallinksend(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("❌ Owner/Admin only!")

    emp = load_employees()
    text = f"📊 STATS\nPool: {len(link_pool)}\n\n"
    for uid, nm in emp.items():
        st = get_stats(uid)
        text += (
            f"👤 {nm}\n"
            f"Sent: {st['sent']} | Copied: {st['copied']}\n"
            f"Cancel: {st['cancelled']} | Expire: {st['expired']}\n\n"
        )
    await update.message.reply_text(text)

async def remove_employee(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id) or len(context.args) != 1:
        return await update.message.reply_text("Usage: /remove Irfan")

    target = context.args[0].strip().lower()
    emp = load_employees()
    for uid, nm in list(emp.items()):
        if nm.lower() == target:
            del emp[uid]
            save_employees(emp)
            pending_by_user.pop(uid, None)
            await context.bot.send_message(uid, "❌ Removed")
            return await update.message.reply_text(f"✅ {nm} removed")
    await update.message.reply_text(f"❌ {target} not found")

async def sheet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id) or len(context.args) != 1:
        return await update.message.reply_text("Usage: /sheet 16/10/25")

    try:
        d = parse_ddmmyy(context.args[0])
        path = daily_csv_path(d)
        if not os.path.exists(path):
            return await update.message.reply_text(f"❌ No data for {context.args[0]}")

        with open(path, "rb") as f:
            await context.bot.send_document(
                chat_id=update.effective_user.id,
                document=f,
                filename=f"sheet_{context.args[0]}.csv",
                caption=f"📄 {context.args[0]}"
            )
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")

# =========================
# Owner/Admin link message (POOL)
# =========================
async def owner_link_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    text = (update.message.text or "").strip()
    if not text.startswith("http"):
        return

    link_pool.append(text)
    await update.message.reply_text(
        f"✅ Link added to POOL!\n"
        f"📦 Total: {len(link_pool)}\n"
        f"💡 Employees REQUEST karega tab milega!"
    )

# =========================
# Assign Link
# =========================
async def assign_link_to_user(context: ContextTypes.DEFAULT_TYPE, user_id: int, link: str):
    name = employee_name(user_id)
    sent_time = datetime.now()
    expiry_time = sent_time + timedelta(seconds=LINK_EXPIRE_SECONDS)

    pending_by_user[user_id] = PendingLink(
        link=link,
        sent_time=sent_time,
        expiry_time=expiry_time,
        request_after=sent_time + timedelta(seconds=REQUEST_COOLDOWN_SECONDS),
        actions_until=sent_time + timedelta(seconds=CANCEL_ACTIVE_SECONDS),
    )

    get_stats(user_id)["sent"] += 1

    append_daily_row(
        name, user_id, link, "pending",
        sent_time=now_str(),
        expiry_time=expiry_time.strftime("%Y-%m-%d %H:%M:%S"),
        note="Assigned"
    )

    await context.bot.send_message(OWNER_ID, f"✅ {name} → got link")
    await send_employee_panel(context, user_id)

    context.job_queue.run_once(
        expire_job,
        when=LINK_EXPIRE_SECONDS,
        data={"user_id": user_id, "link": link},
    )

# =========================
# Jobs
# =========================
async def expire_job(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    user_id = data.get("user_id")
    link = data.get("link")

    pl = pending_by_user.get(user_id)
    if not pl or pl.link != link:
        return

    name = employee_name(user_id)
    st = get_stats(user_id)
    st["expired"] += 1

    # Timer expire -> link back to pool
    link_pool.append(link)

    append_daily_row(
        name, user_id, link, "expired",
        expired_time=now_str(),
        note="Timer expired → pool"
    )

    pending_by_user.pop(user_id, None)
    await context.bot.send_message(user_id, "⌛ Expired! REQUEST new.")
    await context.bot.send_message(OWNER_ID, f"♻️ {name} expired (back to pool)")

# =========================
# Callbacks
# =========================
async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data or ""

    # ---- Owner approvals: employee/admin ----
    if data.startswith("req_emp_") or data.startswith("req_admin_"):
        if not is_owner(user_id):
            return

        parts = data.split("|")
        action, uid_str, name = parts
        target_id = int(uid_str)

        if action == "req_emp_accept":
            emp = load_employees()
            emp[target_id] = name
            save_employees(emp)
            await context.bot.send_message(target_id, "🎉 Approved as EMPLOYEE! /start karo.")
            await query.edit_message_text(f"✅ EMPLOYEE {name} approved")
            await send_employee_panel(context, target_id)
            return

        if action == "req_emp_reject":
            await context.bot.send_message(target_id, "❌ Employee request rejected")
            await query.edit_message_text(f"❌ EMPLOYEE {name} rejected")
            return

        if action == "req_admin_accept":
            admins = load_admins()
            admins[target_id] = name
            save_admins(admins)
            await context.bot.send_message(
                target_id,
                "🎉 Congrats! Ab aap ADMIN ho.\n"
                "Aap Owner ke sath links bhej sakte ho.\n"
                "HTTP links bhejo → POOL\n"
                "Commands: /totallinksend /sheet /remove"
            )
            await query.edit_message_text(f"✅ ADMIN {name} approved")
            return

        if action == "req_admin_reject":
            await context.bot.send_message(target_id, "❌ Admin request rejected")
            await query.edit_message_text(f"❌ ADMIN {name} rejected")
            return

    # ---- Employee actions ----
    if data == "noop":
        return

    if user_id not in load_employees():
        return await context.bot.send_message(user_id, "❌ Not approved employee!")

    pl = pending_by_user.get(user_id)
    name = employee_name(user_id)
    st = get_stats(user_id)

    # REQUEST LINK
    if data == "request_link":
        if pl and datetime.now() < pl.request_after:
            wait = int((pl.request_after - datetime.now()).total_seconds())
            if wait < 0:
                wait = 0
            return await context.bot.send_message(user_id, f"⏳ Wait {wait}s, then REQUEST again.")

        if len(link_pool) == 0:
            return await context.bot.send_message(user_id, "⏳ No links! Owner/Admin bheje!")

        # If old link is still active and user requests new (after cooldown),
        # treat old as done (like "next requested")
        if pl:
            st["copied"] += 1
            append_daily_row(name, user_id, pl.link, "done", done_time=now_str(), note="Requested new after cooldown")
            pending_by_user.pop(user_id, None)

        new_link = link_pool.pop(0)
        await assign_link_to_user(context, user_id, new_link)
        return

    # COPY LINK
    if data == "copy_link":
        if not pl:
            return await context.bot.send_message(user_id, "⚠️ No active link!")

        st["copied"] += 1
        append_daily_row(name, user_id, pl.link, "done", done_time=now_str(), note="Copied ✅")
        pending_by_user.pop(user_id, None)

        await query.edit_message_text(
            f"✅ LINK COPIED!\n<code>{pl.link}</code>\n\n"
            f"💚 Total: {st['copied']}/{MAX_LINKS_PER_USER}\n"
            f"➡️ 1 minute baad REQUEST available hoga."
        )

        await context.bot.send_message(OWNER_ID, f"📋 COPIED: {name}\n{pl.link}")
        await send_employee_panel(context, user_id)
        return

    # CANCEL (5 min window)
    if data == "cancel_link":
        if not pl or datetime.now() > pl.actions_until:
            return await context.bot.send_message(user_id, "❌ Cancel time out!")

        st["cancelled"] += 1
        append_daily_row(name, user_id, pl.link, "cancelled", cancelled_time=now_str(), note="Cancelled → pool")

        link_pool.append(pl.link)
        pending_by_user.pop(user_id, None)

        await context.bot.send_message(user_id, "❌ Cancelled. Link wapas pool me chali gayi.")
        await context.bot.send_message(OWNER_ID, f"🔁 CANCEL: {name}\n{pl.link}")
        await send_employee_panel(context, user_id)
        return

    # EXPIRE/REMOVE manually (5 min window) -> pool me wapas nahi jayegi
    if data == "expire_manual":
        if not pl or datetime.now() > pl.actions_until:
            return await context.bot.send_message(user_id, "❌ Expire time out!")

        st["expired"] += 1
        append_daily_row(name, user_id, pl.link, "expired", expired_time=now_str(), note="Manual remove (not returned)")

        removed_link = pl.link
        pending_by_user.pop(user_id, None)

        await context.bot.send_message(user_id, "🗑 Removed/Expired. Link delete ho gayi.")
        await context.bot.send_message(OWNER_ID, f"🗑 EXPIRE: {name}\n{removed_link}")
        await send_employee_panel(context, user_id)
        return

# =========================
# Main
# =========================
def main():
    ensure_daily_csv()
    ensure_employees_csv()
    ensure_admins_csv()
    print("🚀 Bot ready! Owner + Admin + Employee request system")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("adminamit", admin_request))
    app.add_handler(CommandHandler("adminlist", admin_list))
    app.add_handler(CommandHandler("totallinksend", totallinksend))
    app.add_handler(CommandHandler("remove", remove_employee))
    app.add_handler(CommandHandler("sheet", sheet_cmd))

    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, owner_link_message))

    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
