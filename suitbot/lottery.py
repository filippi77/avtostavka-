"""Часовой тираж: /ticket — номерные билеты, раз в час барабан выбирает победителей.

Билет стоит HOUR_TICKET_PRICE, на игрока — не больше HOUR_TICKET_LIMIT в час. Банк часа (все билеты)
за вычетом комиссии HOUR_RAKE делится между тремя разными игроками по долям HOUR_PLACES (по умолчанию
50/30/20). Если игроков меньше трёх, доли пересчитываются на тех, кто есть; если игрок один — тираж не
проводится, билеты возвращаются. Фишки не выводятся, это игра на виртуальной валюте.
"""

import asyncio
import logging
import random
import time
from datetime import datetime
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .access import SubscriptionChecker
from .config import Config
from .db import DB
from .i18n import t
from .quick import REPLY_TTL, schedule_delete
from .tournament import zone

log = logging.getLogger(__name__)

SHOW_SECONDS = 30  # столько живёт строка с покупкой билета в чате
MEDALS = ("🥇", "🥈", "🥉")


def hour_round(cfg: Config, now: float) -> str:
    """Тираж, в который попадёт билет, купленный сейчас: текущий час по TOURNAMENT_TZ."""
    return datetime.fromtimestamp(now, zone(cfg.tournament_tz)).strftime("%Y-%m-%dT%H")


async def hour_on(cfg: Config, db: DB) -> bool:
    return await db.get_state("hour_lottery_enabled", "1" if cfg.hour_lottery_enabled else "0") == "1"


async def hour_seed(cfg: Config, db: DB) -> int:
    """Добавка владельца к призам каждого тиража (меняется в /admin, нужна для раскрутки)."""
    return int(await db.get_state("hour_seed", str(cfg.hour_seed)))


async def news_text(cfg: Config, db: DB) -> str:
    seed = await hour_seed(cfg, db)
    shares = [round(100 * p / sum(cfg.hour_places)) for p in cfg.hour_places] + [0, 0, 0]
    return t("hr_news", price=cfg.hour_ticket_price, limit=cfg.hour_ticket_limit, p1=shares[0], p2=shares[1], p3=shares[2],
             seed=t("hr_news_seed", seed=fmt(seed)) if seed else "")


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def medal(place: int) -> str:
    return MEDALS[place - 1] if place <= len(MEDALS) else f"{place}."


def winners_text(winners: list[dict]) -> str:
    return "\n".join(f"{medal(w['place'])} <b>{escape(w['name'])}</b> · билет №{w['num']} — <b>{fmt(w['prize'])}</b>"
                     for w in winners)


async def run_hour_draw(cfg: Config, db: DB, bot: Bot, round_: str, rnd=None, pause: float = 1.3) -> dict | None:
    """Проводит тираж часа и показывает «барабан» в чате: сообщение несколько раз меняется, затем по очереди
    открываются места (3-е, 2-е, 1-е) с номером билета, ником и суммой."""
    result = await db.hour_draw(round_, cfg.hour_rake, await hour_seed(cfg, db), cfg.hour_places, rnd)
    if result is None:
        return None
    rnd = rnd or random.SystemRandom()
    chat = await db.get_state("main_chat")
    if not chat:
        return result
    chat = int(chat)
    head = t("hr_head", tickets=result["tickets"], players=result["players"], pool=fmt(result["pool"]),
             prize=fmt(result["prize"]))
    try:
        if not result["winners"]:
            await bot.send_message(chat, t("hr_cancel", tickets=result["tickets"]))
            return result
        msg = await bot.send_message(chat, head + "\n\n" + t("hr_spin", nums="· · ·"))

        async def show(text: str) -> None:
            await bot.edit_message_text(head + "\n\n" + text, chat_id=chat, message_id=msg.message_id)

        for _ in range(5):
            await asyncio.sleep(pause)
            await show(t("hr_spin", nums=" · ".join(f"<b>№{rnd.choice(result['all'])}</b>" for _ in range(3))))
        opened: list[dict] = []
        for w in reversed(result["winners"]):  # сначала младшее место, главный приз — последним
            await asyncio.sleep(pause)
            opened.insert(0, w)
            await show(winners_text(opened))
    except Exception:
        log.exception("failed to show the hourly draw in %s", chat)
    for w in result["winners"]:
        try:
            await bot.send_message(w["user"], t("hr_win_dm", place=w["place"], num=w["num"], prize=fmt(w["prize"])))
        except Exception:
            pass  # личку с ботом игрок мог не открыть
    return result


async def loop(cfg: Config, db: DB, bot: Bot) -> None:
    while True:
        try:
            # разыгрываем все закончившиеся часы с билетами (даже если бот простоял)
            if await hour_on(cfg, db) or await db.hour_pending_rounds("9999"):
                for round_ in await db.hour_pending_rounds(hour_round(cfg, time.time())):
                    await run_hour_draw(cfg, db, bot, round_)
        except Exception:
            log.exception("hourly draw loop failed")
        await asyncio.sleep(20)


def build_router(cfg: Config, db: DB, ensure_user, subs: SubscriptionChecker) -> Router:
    router = Router()

    @router.message(Command("ticket", "tk"), F.from_user, ~F.sender_chat)
    async def on_ticket(message: Message, command: CommandObject, bot: Bot) -> None:
        """/ticket [сколько] — номерные билеты в тираж этого часа."""
        user = await ensure_user(message.from_user)
        in_group = message.chat.type != ChatType.PRIVATE
        arg = (command.args or "1").split()[0]
        count = int(arg) if arg.isdigit() and int(arg) > 0 else 1
        name = escape(user["name"])
        round_ = hour_round(cfg, time.time())
        ok = False
        if not await hour_on(cfg, db):
            text = t("tk_off")
        elif not await subs.is_subscribed(bot, user["id"]):
            text = subs.alert()
        else:
            status, nums = await db.buy_hour_tickets(
                user["id"], cfg.hour_ticket_price, count, round_, cfg.hour_ticket_limit)
            if status == "limit":
                text = t("tk_limit", limit=cfg.hour_ticket_limit)
            elif status == "funds":
                text = t("tk_funds", price=cfg.hour_ticket_price * count,
                         balance=(await db.get_user(user["id"]))["balance"])
            else:
                info = await db.hour_round(round_)
                text = t("tk_ok", name=name, nums=", ".join(f"№{n}" for n in nums), tickets=info["tickets"],
                         pool=fmt(info["pool"]), left=(await db.get_user(user["id"]))["balance"])
                ok = True
        if in_group:
            try:
                await message.delete()
            except Exception:
                pass
            sent = await bot.send_message(message.chat.id, text if ok else f"{name}: {text}")
            schedule_delete(sent, SHOW_SECONDS if ok else REPLY_TTL)
        else:
            await message.answer(text)

    return router
