import asyncio
import io
import json
import logging
import os
import sqlite3
import uuid
from contextlib import closing

import fal_client
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("videousta")

BOT_TOKEN = os.environ["BOT_TOKEN"]
T2V_MODEL = os.environ["FAL_MODEL"]
I2V_MODEL = os.environ["FAL_I2V_MODEL"]
T2V_ARGS = json.loads(os.getenv("FAL_EXTRA_ARGS", "{}"))
I2V_ARGS = json.loads(os.getenv("FAL_I2V_EXTRA_ARGS", "{}"))

ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ALLOWED = {
    int(x) for x in os.getenv("ALLOWED_USERS", "").split(",") if x.strip()
}

# Railway Variables orqali kiriting. Karta raqamini kod ichiga yozmang.
PAYMENT_CARD = os.getenv("PAYMENT_CARD", "")
PAYMENT_OWNER = os.getenv("PAYMENT_OWNER", "")
DB_PATH = os.getenv("DB_PATH", "videousta.sqlite3")

# Har bir muvaffaqiyatli 5 soniyalik video = 1 kredit.
# Boshqa davomiylik/model ishlatilsa, kredit narxini qayta belgilang.
CREDIT_PER_VIDEO = int(os.getenv("CREDIT_PER_VIDEO", "1"))
CUSTOM_CREDIT_PRICE = int(os.getenv("CUSTOM_CREDIT_PRICE", "5000"))
MIN_TOPUP = int(os.getenv("MIN_TOPUP", "10000"))

PACKAGES = {
    "start": {"name": "START", "credits": 10, "price": 50000},
    "standard": {"name": "STANDARD", "credits": 30, "price": 150000},
    "premium": {"name": "PREMIUM", "credits": 100, "price": 500000},
}

TEXT_BTN = "🎬 Matndan video"
IMAGE_BTN = "🖼 Rasmdan video"
PACKAGES_BTN = "📦 Video paketlari"
TOPUP_BTN = "💳 Balans to‘ldirish"
BALANCE_BTN = "👛 Mening balansim"
HISTORY_BTN = "📜 Video tarixim"
HELP_BTN = "☎️ Yordam"
ADMIN_BTN = "⚙️ Admin panel"

dp = Dispatcher()
generation_limit = asyncio.Semaphore(3)
user_modes = {}
user_states = {}


def db():
    return sqlite3.connect(DB_PATH)


def init_db():
    with closing(db()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                credits INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                credits INTEGER NOT NULL,
                package TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                receipt_file_id TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS generations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def upsert_user(m: Message):
    with closing(db()) as conn:
        conn.execute("""
            INSERT INTO users(user_id, username, full_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name
        """, (m.from_user.id, m.from_user.username, m.from_user.full_name))
        conn.commit()


def get_credits(user_id: int) -> int:
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT credits FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        return int(row[0]) if row else 0


def change_credits(user_id: int, amount: int):
    with closing(db()) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users(user_id, credits) VALUES (?, 0)",
            (user_id,)
        )
        conn.execute(
            "UPDATE users SET credits=credits+? WHERE user_id=?",
            (amount, user_id)
        )
        conn.commit()


def reserve_credits(user_id: int, amount: int) -> bool:
    # Atomik yechish: parallel so'rovlarda balans manfiy bo'lib ketmaydi.
    with closing(db()) as conn:
        cur = conn.execute(
            "UPDATE users SET credits=credits-? "
            "WHERE user_id=? AND credits>=?",
            (amount, user_id, amount)
        )
        conn.commit()
        return cur.rowcount == 1


def add_generation(user_id: int, kind: str, model: str, status: str):
    with closing(db()) as conn:
        conn.execute(
            "INSERT INTO generations(user_id,kind,model,status) VALUES(?,?,?,?)",
            (user_id, kind, model, status)
        )
        conn.commit()


def allowed(m: Message) -> bool:
    if ADMIN_ID and m.from_user.id == ADMIN_ID:
        return True
    return not ALLOWED or m.from_user.id in ALLOWED


def is_admin(user_id: int) -> bool:
    return bool(ADMIN_ID) and user_id == ADMIN_ID


def main_keyboard(user_id: int):
    rows = [
        [KeyboardButton(text=TEXT_BTN), KeyboardButton(text=IMAGE_BTN)],
        [KeyboardButton(text=PACKAGES_BTN), KeyboardButton(text=TOPUP_BTN)],
        [KeyboardButton(text=BALANCE_BTN), KeyboardButton(text=HISTORY_BTN)],
        [KeyboardButton(text=HELP_BTN)],
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton(text=ADMIN_BTN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def packages_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"START — 10 kredit / 50 000 so‘m",
            callback_data="buy:start"
        )],
        [InlineKeyboardButton(
            text=f"STANDARD — 30 kredit / 120 000 so‘m",
            callback_data="buy:standard"
        )],
        [InlineKeyboardButton(
            text=f"PREMIUM — 100 kredit / 300 000 so‘m",
            callback_data="buy:premium"
        )],
        [InlineKeyboardButton(text="⬅️ Bosh menyu", callback_data="menu")],
    ])


def payment_review_keyboard(payment_id: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Tasdiqlash", callback_data=f"payok:{payment_id}"
        ),
        InlineKeyboardButton(
            text="❌ Rad etish", callback_data=f"payno:{payment_id}"
        ),
    ]])


def create_payment(user_id: int, amount: int, credits: int, package: str):
    payment_id = uuid.uuid4().hex[:12]
    with closing(db()) as conn:
        conn.execute("""
            INSERT INTO payments(id,user_id,amount,credits,package,status)
            VALUES(?,?,?,?,?,'pending')
        """, (payment_id, user_id, amount, credits, package))
        conn.commit()
    return payment_id


def get_payment(payment_id: str):
    with closing(db()) as conn:
        return conn.execute("""
            SELECT user_id, amount, credits, package, status, receipt_file_id
            FROM payments WHERE id=?
        """, (payment_id,)).fetchone()


async def begin_payment(m: Message, amount: int, credits: int, package: str):
    if not PAYMENT_CARD or not PAYMENT_OWNER:
        return await m.answer(
            "⚠️ To‘lov rekvizitlari hali sozlanmagan. "
            "Admin Railway Variables bo‘limiga PAYMENT_CARD va "
            "PAYMENT_OWNER qiymatlarini kiritsin."
        )

    payment_id = create_payment(m.from_user.id, amount, credits, package)
    user_states[m.from_user.id] = {
        "state": "receipt",
        "payment_id": payment_id
    }
    await m.answer(
        "💳 VIDEO USTA — TO‘LOV\n\n"
        f"To‘lov summasi: {amount:,} so‘m\n".replace(",", " ") +
        f"Hisobga tushadigan kredit: {credits}\n\n"
        f"Karta: {PAYMENT_CARD}\n"
        f"Karta egasi: {PAYMENT_OWNER}\n\n"
        "To‘lovni amalga oshirgach, chek rasmini shu yerga yuboring.\n"
        "⚠️ Balans pul tushumi tekshirilgandan keyin to‘ldiriladi.\n"
        "Bekor qilish: /cancel"
    )


async def notify_admin(bot: Bot, payment_id: str, m: Message):
    row = get_payment(payment_id)
    if not row or not ADMIN_ID:
        return
    user_id, amount, credits, package, status, receipt = row
    username = f"@{m.from_user.username}" if m.from_user.username else "username yo‘q"
    await bot.send_message(
        ADMIN_ID,
        "🧾 YANGI TO‘LOV CHEKI\n\n"
        f"To‘lov ID: {payment_id}\n"
        f"Foydalanuvchi: {m.from_user.full_name}\n"
        f"Telegram ID: {user_id}\n"
        f"Username: {username}\n"
        f"Summa: {amount:,} so‘m\n".replace(",", " ") +
        f"Kredit: {credits}\nPaket: {package or 'Erkin balans'}",
        reply_markup=payment_review_keyboard(payment_id)
    )
    if receipt:
        await bot.send_photo(ADMIN_ID, receipt, caption=f"Chek: {payment_id}")


@dp.message(CommandStart())
async def start(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")
    upsert_user(m)
    user_modes.pop(m.from_user.id, None)
    user_states.pop(m.from_user.id, None)
    await m.answer(
        "👋 Assalomu alaykum!\n\n"
        "🎬 VIDEO USTA — Tasavvur sizdan, video bizdan!\n\n"
        "Matndan video yarating, rasmlarni jonlantiring, "
        "paket xarid qiling yoki balansingizni to‘ldiring.\n\n"
        f"👛 Balansingiz: {get_credits(m.from_user.id)} kredit\n\n"
        "👇 Kerakli xizmatni tanlang:",
        reply_markup=main_keyboard(m.from_user.id)
    )


@dp.message(Command("cancel"))
async def cancel(m: Message):
    user_states.pop(m.from_user.id, None)
    user_modes.pop(m.from_user.id, None)
    await m.answer("Amal bekor qilindi.", reply_markup=main_keyboard(m.from_user.id))


@dp.message(F.text == PACKAGES_BTN)
async def show_packages(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")
    await m.answer("📦 VIDEO USTA PAKETLARI\n\nKerakli paketni tanlang:", reply_markup=packages_keyboard())


@dp.callback_query(F.data.startswith("buy:"))
async def buy_package(c: CallbackQuery):
    if not allowed_message_id(c.from_user.id):
        return await c.answer("Ruxsat yo‘q.", show_alert=True)
    key = c.data.split(":", 1)[1]
    pack = PACKAGES.get(key)
    if not pack:
        return await c.answer("Paket topilmadi.", show_alert=True)
    await c.answer()
    await begin_payment_from_callback(c, pack["price"], pack["credits"], pack["name"])


def allowed_message_id(user_id: int) -> bool:
    return is_admin(user_id) or not ALLOWED or user_id in ALLOWED


async def begin_payment_from_callback(c: CallbackQuery, amount: int, credits: int, package: str):
    if not PAYMENT_CARD or not PAYMENT_OWNER:
        return await c.message.answer(
            "⚠️ To‘lov rekvizitlari sozlanmagan. Admin Railway Variables bo‘limini tekshirsin."
        )
    pid = create_payment(c.from_user.id, amount, credits, package)
    user_states[c.from_user.id] = {"state": "receipt", "payment_id": pid}
    await c.message.answer(
        "💳 TO‘LOV MA’LUMOTLARI\n\n"
        f"Summa: {amount:,} so‘m\n".replace(",", " ") +
        f"Kredit: {credits}\n"
        f"Karta: {PAYMENT_CARD}\n"
        f"Karta egasi: {PAYMENT_OWNER}\n\n"
        "To‘lovdan keyin chek rasmini yuboring.\n"
        "Balans admin pul tushumini tekshirganidan keyin to‘ldiriladi.\n"
        "Bekor qilish: /cancel"
    )


@dp.message(F.text == TOPUP_BTN)
async def topup_info(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")
    user_states[m.from_user.id] = {"state": "topup_amount"}
    await m.answer(
        "💳 ERKIN BALANS TO‘LDIRISH\n\n"
        f"1 kredit = {CUSTOM_CREDIT_PRICE:,} so‘m (sozlanadigan qiymat).\n".replace(",", " ") +
        f"Eng kam to‘lov: {MIN_TOPUP:,} so‘m.\n".replace(",", " ") +
        "To‘ldirmoqchi bo‘lgan summangizni faqat raqam bilan yuboring.\n"
        "Masalan: 50000\n\nBekor qilish: /cancel"
    )


@dp.message(F.text == BALANCE_BTN)
async def balance(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")
    await m.answer(f"👛 Sizning balansingiz: {get_credits(m.from_user.id)} kredit")


@dp.message(F.text == HISTORY_BTN)
async def history(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")
    with closing(db()) as conn:
        rows = conn.execute("""
            SELECT kind,status,created_at FROM generations
            WHERE user_id=? ORDER BY id DESC LIMIT 10
        """, (m.from_user.id,)).fetchall()
    if not rows:
        return await m.answer("Hozircha video yaratish tarixi yo‘q.")
    lines = ["📜 OXIRGI VIDEOLARINGIZ:"]
    for kind, status, created in rows:
        lines.append(f"• {kind} — {status} ({created})")
    await m.answer("\n".join(lines))


@dp.message(F.text == HELP_BTN)
async def help_user(m: Message):
    await m.answer(
        "☎️ Yordam kerakmi?\n"
        "To‘lov bo‘yicha chek yuboring yoki admin bilan bog‘laning."
    )


@dp.message(F.text == ADMIN_BTN)
async def admin_panel(m: Message):
    if not is_admin(m.from_user.id):
        return await m.answer("Bu bo‘lim faqat admin uchun.")
    with closing(db()) as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM payments WHERE status='pending'"
        ).fetchone()[0]
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount),0) FROM payments WHERE status='approved'"
        ).fetchone()[0]
        videos = conn.execute(
            "SELECT COUNT(*) FROM generations WHERE status='success'"
        ).fetchone()[0]
    await m.answer(
        "⚙️ ADMIN PANEL\n\n"
        f"👥 Foydalanuvchilar: {users}\n"
        f"🧾 Kutilayotgan to‘lovlar: {pending}\n"
        f"💰 Tasdiqlangan tushum: {paid:,} so‘m\n".replace(",", " ") +
        f"🎬 Muvaffaqiyatli videolar: {videos}"
    )


@dp.message(F.photo)
async def handle_photo(m: Message, bot: Bot):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")

    state = user_states.get(m.from_user.id, {})
    if state.get("state") == "receipt":
        pid = state["payment_id"]
        file_id = m.photo[-1].file_id
        with closing(db()) as conn:
            conn.execute(
                "UPDATE payments SET receipt_file_id=? WHERE id=? AND user_id=? AND status='pending'",
                (file_id, pid, m.from_user.id)
            )
            conn.commit()
        user_states.pop(m.from_user.id, None)
        await m.answer("✅ Chekingiz adminga yuborildi. Pul tushumi tekshirilgach balansingiz to‘ldiriladi.")
        await notify_admin(bot, pid, m)
        return

    if user_modes.get(m.from_user.id) != "image":
        return await m.answer("Avval 🖼 Rasmdan video tugmasini bosing.")

    user_modes.pop(m.from_user.id, None)
    await generate_video(
        m, bot, kind="image", model=I2V_MODEL,
        prompt=m.caption or "natural, smooth motion",
        image_message=m
    )


@dp.message(F.text)
async def handle_text(m: Message, bot: Bot):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo‘q.")

    state = user_states.get(m.from_user.id, {})
    if state.get("state") == "topup_amount":
        try:
            amount = int(m.text.replace(" ", "").replace(",", ""))
        except ValueError:
            return await m.answer("Summani faqat raqam bilan yuboring. Masalan: 50000")
        if amount < MIN_TOPUP:
            return await m.answer(f"Eng kam to‘lov {MIN_TOPUP:,} so‘m.".replace(",", " "))
        credits = amount // CUSTOM_CREDIT_PRICE
        if credits < 1:
            return await m.answer("Bu summa uchun kredit yetarli emas.")
        user_states.pop(m.from_user.id, None)
        return await begin_payment(m, amount, credits, "Erkin balans")

    if m.text == TEXT_BTN:
        user_modes[m.from_user.id] = "text"
        return await m.answer(
            "🎬 MATNDAN VIDEO\n\nVideo g‘oyangizni batafsil yozing. "
            "Har bir muvaffaqiyatli 5 soniyalik video uchun "
            f"{CREDIT_PER_VIDEO} kredit yechiladi.\n\nBekor qilish: /cancel"
        )

    if m.text == IMAGE_BTN:
        user_modes[m.from_user.id] = "image"
        return await m.answer(
            "🖼 RASMDAN VIDEO\n\nRasmni yuboring va izohiga harakat tavsifini yozing. "
            "Har bir muvaffaqiyatli 5 soniyalik video uchun "
            f"{CREDIT_PER_VIDEO} kredit yechiladi.\n\nBekor qilish: /cancel"
        )

    if user_modes.get(m.from_user.id) == "text":
        user_modes.pop(m.from_user.id, None)
        return await generate_video(
            m, bot, kind="text", model=T2V_MODEL, prompt=m.text
        )

    await m.answer("👇 Menyudan kerakli xizmatni tanlang.", reply_markup=main_keyboard(m.from_user.id))


async def generate_video(
    m: Message, bot: Bot, kind: str, model: str,
    prompt: str, image_message: Message = None
):
    if not reserve_credits(m.from_user.id, CREDIT_PER_VIDEO):
        return await m.answer(
            "❌ Balansingizda kredit yetarli emas.\n"
            "📦 Video paketlari yoki 💳 Balans to‘ldirish bo‘limidan foydalaning.",
            reply_markup=main_keyboard(m.from_user.id)
        )

    wait = await m.answer("⏳ Video yaratilmoqda. Iltimos, kuting...")
    try:
        args = {"prompt": prompt}
        if kind == "image":
            buf = io.BytesIO()
            await bot.download(image_message.photo[-1], destination=buf)
            image_url = await fal_client.upload_async(buf.getvalue(), "image/jpeg")
            args["start_image_url"] = image_url
            args.update(I2V_ARGS)
        else:
            args.update(T2V_ARGS)

        async with generation_limit:
            result = await fal_client.subscribe_async(model, arguments=args)

        video_url = result["video"]["url"]
        add_generation(m.from_user.id, kind, model, "success")
        await m.answer_video(
            video=video_url,
            caption=f"✅ Videongiz tayyor!\nSarflandi: {CREDIT_PER_VIDEO} kredit\n"
                    f"Qolgan balans: {get_credits(m.from_user.id)} kredit"
        )
    except Exception:
        log.exception("Video generation failed")
        change_credits(m.from_user.id, CREDIT_PER_VIDEO)
        add_generation(m.from_user.id, kind, model, "failed_refunded")
        await m.answer("❌ Video yaratishda xatolik yuz berdi. Kredit balansingizga qaytarildi.")
    finally:
        try:
            await wait.delete()
        except Exception:
            pass


@dp.callback_query(F.data.startswith("payok:"))
async def approve_payment(c: CallbackQuery, bot: Bot):
    if not is_admin(c.from_user.id):
        return await c.answer("Faqat admin.", show_alert=True)
    pid = c.data.split(":", 1)[1]
    row = get_payment(pid)
    if not row:
        return await c.answer("To‘lov topilmadi.", show_alert=True)
    user_id, amount, credits, package, status, receipt = row
    if status != "pending" or not receipt:
        return await c.answer("To‘lov kutilayotgan holatda emas yoki chek yo‘q.", show_alert=True)

    with closing(db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT status,user_id,credits FROM payments WHERE id=?", (pid,)
        ).fetchone()
        if not current or current[0] != "pending":
            conn.rollback()
            return await c.answer("Bu to‘lov oldin ko‘rib chiqilgan.", show_alert=True)
        conn.execute(
            "UPDATE payments SET status='approved',reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
            (pid,)
        )
        conn.execute(
            "INSERT OR IGNORE INTO users(user_id,credits) VALUES(?,0)",
            (user_id,)
        )
        conn.execute(
            "UPDATE users SET credits=credits+? WHERE user_id=?",
            (credits, user_id)
        )
        conn.commit()

    await c.answer("To‘lov tasdiqlandi.")
    await c.message.edit_reply_markup(reply_markup=None)
    await bot.send_message(
        user_id,
        "✅ TO‘LOV TASDIQLANDI!\n\n"
        f"Hisobingizga {credits} kredit qo‘shildi.\n"
        f"Joriy balans: {get_credits(user_id)} kredit."
    )


@dp.callback_query(F.data.startswith("payno:"))
async def reject_payment(c: CallbackQuery, bot: Bot):
    if not is_admin(c.from_user.id):
        return await c.answer("Faqat admin.", show_alert=True)
    pid = c.data.split(":", 1)[1]
    row = get_payment(pid)
    if not row:
        return await c.answer("To‘lov topilmadi.", show_alert=True)
    user_id, amount, credits, package, status, receipt = row
    if status != "pending":
        return await c.answer("Bu to‘lov oldin ko‘rib chiqilgan.", show_alert=True)
    with closing(db()) as conn:
        conn.execute(
            "UPDATE payments SET status='rejected',reviewed_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='pending'", (pid,)
        )
        conn.commit()
    await c.answer("To‘lov rad etildi.")
    await c.message.edit_reply_markup(reply_markup=None)
    await bot.send_message(
        user_id,
        "❌ To‘lovingiz tasdiqlanmadi. Iltimos, chek va to‘lov ma’lumotlarini tekshirib, admin bilan bog‘laning."
    )


async def main():
    init_db()
    if not ADMIN_ID:
        log.warning("ADMIN_ID sozlanmagan: admin panel ishlamaydi.")
    bot = Bot(BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
