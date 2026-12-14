"""Репутация: «+» или «спасибо» в ответ на сообщение игрока.

Бот считает репутацию и начисляет получателю REP_REWARD фишек. Чтобы плюсы нельзя было накрутить вдвоём,
действуют лимиты (см. config): плюсов в сутки от одного игрока, один получатель — раз в REP_PAIR_HOURS часов,
фишки получателю — не чаще REP_DAILY_RECEIVE раз в сутки, ставить плюсы можно с аккаунта, который в боте
не меньше REP_MIN_DAYS дней. Себе и ботам плюсы не засчитываются.
"""

import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.types import Message

from .config import Config
from .db import DB
from .i18n import t
from .quick import REPLY_TTL, schedule_delete

# Короткое сообщение, которое целиком — благодарность: «+», «++», «спасибо», «спс», «благодарю», «rahmat»…
_THANKS = re.compile(
    r"^\W*(\++|спасибо|спс|благодарю|благодарствую|сенкс|thanks|thx|ty|rahmat|raxmat|katta rahmat)\W*$", re.IGNORECASE)
_THANKS_IN_TEXT = re.compile(r"\b(спасибо|благодарю|rahmat|raxmat)\b", re.IGNORECASE)


def is_thanks(text: str | None) -> bool:
    """«+» или «спасибо» — отдельным сообщением или в коротком сообщении (до 5 слов)."""
    if not text or len(text) > 60:
        return False
    text = text.strip()
    return bool(_THANKS.match(text) or (len(text.split()) <= 5 and _THANKS_IN_TEXT.search(text)))


async def rep_on(cfg: Config, db: DB) -> bool:
    return await db.get_state("rep_enabled", "1" if cfg.rep_enabled else "0") == "1"


def build_router(cfg: Config, db: DB, ensure_user) -> Router:
    router = Router()
    in_group = F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP})

    def to_person(message: Message) -> bool:
        reply = message.reply_to_message
        return bool(reply and reply.from_user and not reply.from_user.is_bot and not reply.sender_chat
                    and not reply.is_automatic_forward)

    @router.message(in_group, F.from_user, ~F.sender_chat, F.reply_to_message, F.text,
                    F.text.func(is_thanks), F.func(to_person))
    async def on_thanks(message: Message, bot: Bot) -> None:
        if not await rep_on(cfg, db):
            return
        giver = await ensure_user(message.from_user)
        receiver = await ensure_user(message.reply_to_message.from_user)
        status, paid = await db.give_rep(giver["id"], receiver["id"], message.chat.id, cfg.rep_reward,
                                         cfg.rep_daily_give, cfg.rep_daily_receive, cfg.rep_pair_hours, cfg.rep_min_days)
        if status != "ok":
            return  # лишние и неподходящие плюсы молча игнорируем, чтобы не засорять чат
        total = await db.rep_total(receiver["id"])
        name = escape(receiver["name"])
        text = t("rep_ok", name=name, total=total, paid=f"{paid:,}".replace(",", " ")) if paid else t(
            "rep_ok_nochips", name=name, total=total)
        sent = await bot.send_message(message.chat.id, text, reply_to_message_id=message.reply_to_message.message_id)
        schedule_delete(sent, REPLY_TTL * 2)

    @router.message(Command("rep"), in_group, F.from_user, ~F.sender_chat)
    async def on_rep(message: Message, bot: Bot) -> None:
        """/rep — своя репутация и топ; в ответ на чьё-то сообщение — репутация этого игрока."""
        target = message.reply_to_message.from_user if to_person(message) else message.from_user
        user = await ensure_user(target)
        top = await db.rep_top(5)
        lines = [t("rep_me", name=escape(user["name"]), total=await db.rep_total(user["id"]))]
        if top:
            lines.append(t("rep_top"))
            lines += [f"{i}. {escape(r['name'])} — {r['rep']}" for i, r in enumerate(top, 1)]
        try:
            await message.delete()
        except Exception:
            pass
        sent = await bot.send_message(message.chat.id, "\n".join(lines))
        schedule_delete(sent, REPLY_TTL * 2)

    return router
