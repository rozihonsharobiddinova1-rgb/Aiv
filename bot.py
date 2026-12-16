
import asyncio
import io
import json
import logging
import os

import fal_client
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton
)

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.environ["BOT_TOKEN"]

T2V_MODEL = os.environ["FAL_MODEL"]
I2V_MODEL = os.environ["FAL_I2V_MODEL"]

T2V_ARGS = json.loads(os.getenv("FAL_EXTRA_ARGS", "{}"))
I2V_ARGS = json.loads(os.getenv("FAL_I2V_EXTRA_ARGS", "{}"))

ALLOWED = {
    int(x) for x in os.getenv("ALLOWED_USERS", "").split(",")
    if x.strip()
}

dp = Dispatcher()
limit = asyncio.Semaphore(3)

TEXT_BTN = "🎬 Matndan video"
IMAGE_BTN = "🖼 Rasmdan video"

user_modes = {}

keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text=TEXT_BTN),
            KeyboardButton(text=IMAGE_BTN)
        ]
    ],
    resize_keyboard=True
)


def allowed(m: Message) -> bool:
    return not ALLOWED or m.from_user.id in ALLOWED


@dp.message(CommandStart())
async def start(m: Message):

    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")

    user_modes.pop(m.from_user.id, None)

    await m.answer(
        "👋 Assalomu alaykum!\n\n"
        "🤖 AI VIDEO BOT ga xush kelibsiz!\n\n"
        "Bu bot orqali sun'iy intellekt yordamida "
        "osongina video yaratishingiz mumkin.\n\n"
        "👇 Kerakli xizmatni tanlang:",
        reply_markup=keyboard
    )


# MATNDAN VIDEO TUGMASI
@dp.message(F.text == TEXT_BTN)
async def text_button(m: Message):

    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")

    user_modes[m.from_user.id] = "text"

    await m.answer(
        "🎬 MATNDAN VIDEO YARATISH\n\n"
        "1️⃣ Video uchun g'oyangizni matn shaklida yozing.\n\n"
        "2️⃣ Qanday sahna, harakat va muhit "
        "bo'lishini batafsil tasvirlang.\n\n"
        "3️⃣ Matnni yuboring va AI videoni yaratsin.\n\n"
        "✍️ Endi video tavsifini yuboring!"
    )


# RASMDAN VIDEO TUGMASI
@dp.message(F.text == IMAGE_BTN)
async def image_button(m: Message):

    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")

    user_modes[m.from_user.id] = "image"

    await m.answer(
        "🖼 RASMDAN VIDEO YARATISH\n\n"
        "1️⃣ Jonlantirmoqchi bo'lgan rasmingizni yuboring.\n\n"
        "2️⃣ Rasm bilan birga qanday harakat "
        "bo'lishini yozing.\n\n"
        "3️⃣ AI rasmingizni videoga aylantiradi.\n\n"
        "📸 Endi rasm yuboring!"
    )


# VIDEO YARATISH FUNKSIYASI
async def run_model(m: Message, model: str, args: dict):

    wait = await m.answer(
        "⏳ Video yaratilmoqda...\n\n"
        "Iltimos, 1-3 daqiqa kuting."
    )

    try:
        async with limit:
            result = await fal_client.subscribe_async(
                model,
                arguments=args
            )

        video_url = result["video"]["url"]

        await m.answer_video(
            video=video_url,
            caption="✅ Videongiz tayyor!"
        )

    except Exception as e:
        logging.exception("Video yaratishda xatolik")

        await m.answer(
            f"❌ Xatolik yuz berdi:\n{e}"
        )

    finally:
        await wait.delete()


# RASMDAN VIDEO
@dp.message(F.photo)
async def from_photo(m: Message, bot: Bot):

    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")

    if user_modes.get(m.from_user.id) != "image":
        return await m.answer(
            "Avval 🖼 Rasmdan video tugmasini bosing."
        )

    user_modes.pop(m.from_user.id, None)

    buf = io.BytesIO()

    await bot.download(
        m.photo[-1],
        destination=buf
    )

    image_url = await fal_client.upload_async(
        buf.getvalue(),
        "image/jpeg"
    )

    prompt = m.caption or "natural, smooth motion"

    args = {
        "prompt": prompt,
        "start_image_url": image_url,
        **I2V_ARGS
    }

    await run_model(m, I2V_MODEL, args)


# MATNDAN VIDEO
@dp.message(F.text)
async def from_text(m: Message):

    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")

    if user_modes.get(m.from_user.id) != "text":
        return await m.answer(
            "👇 Video yaratish uchun avval tugmalardan birini tanlang."
        )

    user_modes.pop(m.from_user.id, None)

    args = {
        "prompt": m.text,
        **T2V_ARGS
    }

    await run_model(m, T2V_MODEL, args)


async def main():

    bot = Bot(BOT_TOKEN)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
