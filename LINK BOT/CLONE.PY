import os
import re
import csv
import json
from datetime import datetime, timezone

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ================== CONFIG ==================
# Best practice: env vars use karo:
# setx BOT_TOKEN "xxxxx"
# setx OWNER_ID "6811664913"
BOT_TOKEN = os.getenv("BOT_TOKEN", "8279210752:AAHFCTw92Mu4lzSTroNN-RM0g5tMI0w2fBM").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "6811664913"))

DATA_DIR = "data"
USERS_DIR = os.path.join(DATA_DIR, "users")
STATE_FILE = os.path.join(DATA_DIR, "state.json")

DEFAULT_DOMAIN = "outlook.com"

# local-part allowed: letters digits . _ -
LOCAL_PART_OK = re.compile(r"^[a-zA-Z0-9._-]+$")


# ================== STORAGE ==================
def ensure_dirs():
    os.makedirs(USERS_DIR, exist_ok=True)


def load_state():
    ensure_dirs()
    if not os.path.exists(STATE_FILE):
        return {"approved": {}, "pending": {}}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state):
    ensure_dirs()
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def now_ts():
    return datetime.now(timezone.utc).isoformat()


def safe_name(name: str) -> str:
    name = (name or "user").strip()
    name = re.sub(r"[^a-zA-Z0-9_\- ]+", "", name)
    name = re.sub(r"\s+", "_", name).strip("_")
    return name[:40] if name else "user"


def user_csv_path(user_id: int, full_name: str) -> str:
    return os.path.join(USERS_DIR, f"{user_id}_{safe_name(full_name)}.csv")


def append_row(csv_path: str, row: dict):
    ensure_dirs()
    file_exists = os.path.exists(csv_path)
    fieldnames = ["name", "username", "account", "status", "action", "raw", "ts"]

    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def merge_all_csv(out_path: str):
    ensure_dirs()
    fieldnames = ["name", "username", "account", "status", "action", "raw", "ts"]

    with open(out_path, "w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=fieldnames)
        writer.writeheader()

        for fn in os.listdir(USERS_DIR):
            if not fn.lower().endswith(".csv"):
                continue
            p = os.path.join(USERS_DIR, fn)
            with open(p, "r", newline="", encoding="utf-8") as inp:
                reader = csv.DictReader(inp)
                for r in reader:
                    writer.writerow({k: r.get(k, "") for k in fieldnames})


# ================== NORMALIZER ==================
def normalize_account(text: str):
    """
    Accepts:
      - local-part only: sdhsjdbds323 -> sdhsjdbds323@outlook.com
      - full email: abc@outlook.com -> abc@outlook.com
      - other domain: abc@gmail.com -> abc@outlook.com (domain forced)
    """
    raw = (text or "").strip()
    if not raw:
        return False, "", "empty"

    raw_nospace = re.sub(r"\s+", "", raw)
    raw_nospace = raw_nospace.replace("mailto:", "").replace("<", "").replace(">", "")

    if "@" in raw_nospace:
        local = raw_nospace.split("@", 1)[0].strip()
    else:
        local = raw_nospace.strip()

    if not local:
        return False, "", "no_local_part"

    if not LOCAL_PART_OK.match(local):
        # still build what it "would" become for reference
        return False, f"{local}@{DEFAULT_DOMAIN}", "bad_chars"

    normalized = f"{local}@{DEFAULT_DOMAIN}".lower()
    return True, normalized, "ok"


# ================== HELPERS ==================
def is_owner(user_id: int) -> bool:
    return OWNER_ID != 0 and user_id == OWNER_ID


def user_identity(update: Update):
    u = update.effective_user
    return (u.id, (u.full_name or "User"), (u.username or ""))


def approved(state, user_id: int) -> bool:
    return str(user_id) in state.get("approved", {})


def pending(state, user_id: int) -> bool:
    return str(user_id) in state.get("pending", {})


# ================== UI TEXT ==================
def badge(text: str) -> str:
    return f"• {text}"


WELCOME_USER = (
    "━━━━━━━━━━━━━━━━━━━━\n"
    "  CLONE PANEL BOT\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    f"{badge('Access request owner ko bhej di hai.')}\n"
)

APPROVED_TEXT = (
    "━━━━━━━━━━━━━━━━━━━━\n"
    "✅ REQUEST APPROVED\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    f"{badge('Ab accounts bhejo (1 line = 1).')}\n"
    f"{badge('Sirf ID bhejo: sdhsjdbds323  (auto @outlook.com add ho jayega).')}\n"
    f"{badge('CSV: /myaccounts')}\n"
)

REJECTED_TEXT = (
    "━━━━━━━━━━━━━━━━━━━━\n"
    "❌ REQUEST REJECTED\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    f"{badge('Owner ne request reject kar di.')}\n"
)


# ================== COMMANDS ==================
async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid, name, username = user_identity(update)
    await update.message.reply_text(
        f"Your ID: {uid}\nName: {name}\nUsername: @{username if username else 'N/A'}"
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = load_state()
    uid, name, username = user_identity(update)

    if is_owner(uid):
        await update.message.reply_text(
            "━━━━━━━━━━━━━━━━━━━━\n"
            "👑 OWNER PANEL\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{badge('Export all CSV: /clonecsv')}\n"
            f"{badge('Your ID: /whoami')}\n"
        )
        return

    if approved(state, uid):
        await update.message.reply_text(APPROVED_TEXT)
        return

    if pending(state, uid):
        await update.message.reply_text(
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ PENDING\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{badge('Aapki request pending hai.')}\n"
        )
        return

    # create pending
    state["pending"][str(uid)] = {"name": name, "username": username, "ts": now_ts()}
    save_state(state)

    if OWNER_ID == 0:
        await update.message.reply_text("OWNER_ID set nahi hai. Owner ko request send nahi ho sakti.")
        return

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Accept", callback_data=f"req:accept:{uid}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"req:reject:{uid}"),
        ]
    ])

    uname_display = f"@{username}" if username else "N/A"
    owner_text = (
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📩 NEW ACCESS REQUEST\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{badge(f'Name: {name}')}\n"
        f"{badge(f'Username: {uname_display}')}\n"
        f"{badge(f'ID: {uid}')}\n"
    )

    await context.bot.send_message(chat_id=OWNER_ID, text=owner_text, reply_markup=kb)
    await update.message.reply_text(WELCOME_USER + badge("Owner decision ka wait karo."))


async def on_request_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not is_owner(query.from_user.id):
        await query.edit_message_text("Not allowed.")
        return

    parts = (query.data or "").split(":")
    if len(parts) != 3:
        await query.edit_message_text("Invalid action.")
        return

    action = parts[1]
    target_uid = parts[2]

    state = load_state()
    req = state.get("pending", {}).get(str(target_uid))
    if not req:
        await query.edit_message_text("Request not found (maybe already handled).")
        return

    # remove pending
    state["pending"].pop(str(target_uid), None)

    if action == "accept":
        state["approved"][str(target_uid)] = {
            "name": req.get("name", ""),
            "username": req.get("username", ""),
            "approved_ts": now_ts(),
        }
        save_state(state)

        await context.bot.send_message(chat_id=int(target_uid), text=APPROVED_TEXT)
        await query.edit_message_text(f"✅ Accepted: {req.get('name','user')} (ID {target_uid})")

    elif action == "reject":
        save_state(state)
        await context.bot.send_message(chat_id=int(target_uid), text=REJECTED_TEXT)
        await query.edit_message_text(f"❌ Rejected: {req.get('name','user')} (ID {target_uid})")

    else:
        await query.edit_message_text("Unknown action.")

async def cmd_myaccounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = load_state()
    uid, name, _ = user_identity(update)

    if not approved(state, uid):
        await update.message.reply_text("Aap approved nahi ho. Pehle /start karke approval lo.")
        return

    path = user_csv_path(uid, name)
    if not os.path.exists(path):
        await update.message.reply_text("Abhi tak koi account save nahi hua.")
        return

    with open(path, "rb") as f:
        doc = InputFile(f, filename=os.path.basename(path))  # [web:31]
        await update.message.reply_document(document=doc, filename=os.path.basename(path))


async def cmd_clonecsv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid, _, _ = user_identity(update)
    if not is_owner(uid):
        await update.message.reply_text("Only owner can use this.")
        return

    out_path = os.path.join(DATA_DIR, "clone_all_employees.csv")
    merge_all_csv(out_path)

    with open(out_path, "rb") as f:
        doc = InputFile(f, filename="clone_all_employees.csv")  # [web:31]
        await update.message.reply_document(document=doc, filename="clone_all_employees.csv")



# ================== ACCOUNT INGEST ==================
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    state = load_state()
    uid, name, username = user_identity(update)

    if not approved(state, uid):
        return

    text = update.message.text.strip()
    if text.startswith("/"):
        return

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return

    csv_path = user_csv_path(uid, name)

    saved = 0
    rejected = 0

    for raw in lines:
        ok, normalized, reason = normalize_account(raw)

        if ok:
            append_row(csv_path, {
                "name": name,
                "username": f"@{username}" if username else "",
                "account": normalized,
                "status": "done",
                "action": "accept",
                "raw": raw,
                "ts": now_ts(),
            })
            saved += 1
        else:
            append_row(csv_path, {
                "name": name,
                "username": f"@{username}" if username else "",
                "account": normalized if normalized else "",
                "status": reason,
                "action": "reject",
                "raw": raw,
                "ts": now_ts(),
            })
            rejected += 1

    if saved:
        await update.message.reply_text(
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✅ SAVED\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{badge(f'{saved} account saved (auto @outlook.com).')}\n"
        )
    if rejected:
        await update.message.reply_text(
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ REJECTED\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"{badge(f'{rejected} input reject hua (bad chars/empty).')}\n"
            f"{badge('Allowed: letters, numbers, dot(.), underscore(_), dash(-)')}\n"
        )


# ================== MAIN ==================
def main():
    ensure_dirs()
    if not BOT_TOKEN:
        raise SystemExit("Set BOT_TOKEN env var first (recommended).")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("myaccounts", cmd_myaccounts))
    app.add_handler(CommandHandler("clonecsv", cmd_clonecsv))

    app.add_handler(CallbackQueryHandler(on_request_decision, pattern=r"^req:(accept|reject):\d+$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    app.run_polling()


if __name__ == "__main__":
    main()
