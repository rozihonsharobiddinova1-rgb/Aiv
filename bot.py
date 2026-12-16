import asyncio
import io
import json
import logging
import os

import fal_client
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.environ["BOT_TOKEN"]
# Matndan video modeli
T2V_MODEL = os.environ["FAL_MODEL"]
# Rasmdan video modeli
I2V_MODEL = os.environ["FAL_I2V_MODEL"]
# Qo'shimcha parametrlar, masalan: {"duration": "5"}
T2V_ARGS = json.loads(os.getenv("FAL_EXTRA_ARGS", "{}"))
I2V_ARGS = json.loads(os.getenv("FAL_I2V_EXTRA_ARGS", "{}"))
# Ruxsat berilgan Telegram ID lar (vergul bilan). Bo'sh = hamma.
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USERS", "").split(",") if x.strip()}

dp = Dispatcher()
limit = asyncio.Semaphore(3)


async def run_model(m: Message, model: str, args: dict):
    wait = await m.answer("Video yaratilmoqda, 1-3 daqiqa kuting...")
    try:
        async with limit:
            result = await fal_client.subscribe_async(model, arguments=args)
        await m.answer_video(video=result["video"]["url"], caption="Tayyor!")
    except Exception as e:
        logging.exception("Xatolik")
        await m.answer(f"Xatolik: {e}")
    finally:
        await wait.delete()


def allowed(m: Message) -> bool:
    return not ALLOWED or m.from_user.id in ALLOWED


@dp.message(CommandStart())
async def start(m: Message):
    await m.answer(
        "Salom!\n"
        "• Matn yozing: matndan video\n"
        "• Rasm yuboring (izohga tavsif yozing): rasmdan video"
    )


@dp.message(F.photo)
async def from_photo(m: Message, bot: Bot):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")
    buf = io.BytesIO()
    await bot.download(m.photo[-1], destination=buf)  # eng katta o'lcham
    image_url = await fal_client.upload_async(buf.getvalue(), "image/jpeg")
    prompt = m.caption or "natural, smooth motion"
    await run_model(m, I2V_MODEL, {"prompt": prompt, "start_image_url": image_url, **I2V_ARGS})


@dp.message(F.text)
async def from_text(m: Message):
    if not allowed(m):
        return await m.answer("Sizda ruxsat yo'q.")
    await run_model(m, T2V_MODEL, {"prompt": m.text, **T2V_ARGS})


async def main():
    await dp.start_polling(Bot(BOT_TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
