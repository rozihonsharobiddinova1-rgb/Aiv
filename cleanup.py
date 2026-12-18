"""Chatni tozalash: yangi menyu buyrug'ida eski xabarlar o'chiriladi.

Yaratilgan videolar (sendVideo) kuzatilmaydi, shuning uchun o'chmaydi.
O'chirish uchun Railway Variables'ga CLEAN_CHAT=0 qo'shing.
"""
import os
from collections import defaultdict

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import SendMessage
from aiogram.types import Message

CLEAN_CHAT = os.getenv("CLEAN_CHAT", "1") != "0"
MAX_TRACKED = 300
chat_msgs = defaultdict(list)

# Bu xabarlar o'chirilmaydi (admin tasdiqlash tugmalari va to'lov natijalari)
KEEP_PREFIXES = (
    "🧾 YANGI TO‘LOV CHEKI",
    "✅ TO‘LOV TASDIQLANDI",
    "❌ To‘lovingiz tasdiqlanmadi",
)


def track_message(chat_id, message_id):
    try:
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return
    items = chat_msgs[chat_id]
    items.append(message_id)
    if len(items) > MAX_TRACKED:
        del items[:len(items) - MAX_TRACKED]


async def cleanup_chat(bot, chat_id: int, keep=()):
    current = chat_msgs.get(chat_id, [])
    to_delete = [i for i in current if i not in keep]
    chat_msgs[chat_id] = [i for i in current if i in keep]
    for k in range(0, len(to_delete), 100):
        chunk = to_delete[k:k + 100]
        try:
            await bot.delete_messages(chat_id, chunk)
        except Exception:
            for mid in chunk:
                try:
                    await bot.delete_message(chat_id, mid)
                except Exception:
                    pass  # 48 soatdan eski yoki allaqachon o'chirilgan


class TrackSentMiddleware(BaseRequestMiddleware):
    """Botning matnli xabarlarini eslab qoladi (videolar kiritilmaydi)."""

    async def __call__(self, make_request, bot, method):
        result = await make_request(bot, method)
        if isinstance(method, SendMessage):
            text = method.text or ""
            message_id = getattr(result, "message_id", None)
            if message_id and not text.startswith(KEEP_PREFIXES):
                track_message(method.chat_id, message_id)
        return result


class CleanupMiddleware(BaseMiddleware):
    """Menyu buyrug'i kelganda oldingi xabarlarni o'chiradi."""

    def __init__(self, menu_texts):
        self.menu_texts = set(menu_texts)

    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and event.chat.type == "private":
            text = event.text or ""
            cmd = text.split()[0].split("@")[0] if text.startswith("/") else ""
            if text in self.menu_texts or cmd in ("/start", "/cancel"):
                await cleanup_chat(
                    data["bot"], event.chat.id, keep={event.message_id}
                )
            track_message(event.chat.id, event.message_id)
        return await handler(event, data)


def setup_cleanup(bot, dp, menu_texts) -> bool:
    if not CLEAN_CHAT:
        return False
    bot.session.middleware(TrackSentMiddleware())
    dp.message.outer_middleware(CleanupMiddleware(menu_texts))
    return True
