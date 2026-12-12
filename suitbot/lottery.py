"""Лотерея за фишки: /lottery — билет с мгновенным призом и участием в главном розыгрыше дня.

Фишки не выводятся, поэтому это игра на виртуальной валюте. Билет списывает LOTTERY_PRICE,
мгновенный приз берётся по таблице LOTTERY_PRIZES, а сам билет попадает в розыгрыш
LOTTERY_JACKPOT, который бот проводит раз в сутки (в LOTTERY_DRAW_HOUR по TOURNAMENT_TZ).
Шанс на джекпот пропорционален числу билетов за день (не больше LOTTERY_DAILY_LIMIT на игрока).
"""

import asyncio
import logging
import random
import time
from datetime import datetime, timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.types import Message

from .access import SubscriptionChecker
from .config import Config
from .db import DB
from .i18n import t
from .quick import REPLY_TTL, schedule_delete
from .tournament import zone

log = logging.getLogger(__name__)

SHOW_SECONDS = 30  # столько живёт строка с обычным результатом в чате; крупные выигрыши остаются
BIG_PRIZE = 1000


async def lottery_on(cfg: Config, db: DB) -> bool:
    return await db.get_state("lottery_enabled", "1" if cfg.lottery_enabled else "0") == "1"


def pick_prize(prizes: tuple[tuple[int, int], ...], rnd=None) -> int:
    """Случайный приз по весам из 10 000; остаток — 0 (без приза)."""
    rnd = rnd or random.SystemRandom()
    roll = rnd.randrange(10_000)
    for prize, weight in prizes:
        if roll < weight:
            return prize
        roll -= weight
    return 0


def day_of(cfg: Config, now: float) -> str:
    """Розыгрыш, в который попадает билет, купленный сейчас: после часа розыгрыша — завтрашний."""
    local = datetime.fromtimestamp(now, zone(cfg.tournament_tz))
    if local.hour >= cfg.lottery_draw_hour:
        local += timedelta(days=1)
    return local.strftime("%Y-%m-%d")


async def announce_draw(cfg: Config, db: DB, bot: Bot, day: str) -> None:
    result = await db.lottery_draw(day, cfg.lottery_jackpot)
    if result is None:
        return
    if result["winner"] is None:
        text = t("lot_draw_none")
    else:
        text = t("lot_draw_win", prize=f"{result['prize']:,}".replace(",", " "), name=escape(result["name"]),
                 tickets=result["tickets"], players=result["players"], hour=cfg.lottery_draw_hour)
    chats = {await db.get_state("main_chat")} - {None}
    for chat in chats:
        try:
            await bot.send_message(int(chat), text)
        except Exception:
            log.exception("failed to announce lottery draw to %s", chat)
    if result["winner"] is not None:
        try:
            await bot.send_message(result["winner"], text)
        except Exception:
            pass  # личку с ботом игрок мог не открыть


async def loop(cfg: Config, db: DB, bot: Bot) -> None:
    while True:
        try:
            now = time.time()
            local = datetime.fromtimestamp(now, zone(cfg.tournament_tz))
            if local.hour >= cfg.lottery_draw_hour and await lottery_on(cfg, db):
                await announce_draw(cfg, db, bot, local.strftime("%Y-%m-%d"))
        except Exception:
            log.exception("lottery loop failed")
        await asyncio.sleep(30)


def build_router(cfg: Config, db: DB, ensure_user, subs: SubscriptionChecker) -> Router:
    router = Router()

    @router.message(Command("lottery", "lot"), F.from_user, ~F.sender_chat)
    async def on_lottery(message: Message, bot: Bot) -> None:
        user = await ensure_user(message.from_user)
        in_group = message.chat.type != ChatType.PRIVATE
        name = escape(user["name"])
        big = False
        if not await lottery_on(cfg, db):
            text = t("lot_off")
        elif not await subs.is_subscribed(bot, user["id"]):
            text = subs.alert()
        else:
            prize = pick_prize(cfg.lottery_prizes)
            status, n = await db.buy_lottery_ticket(
                user["id"], cfg.lottery_price, prize, day_of(cfg, time.time()), cfg.lottery_daily_limit)
            if status == "limit":
                text = t("lot_limit", limit=cfg.lottery_daily_limit)
            elif status == "funds":
                text = t("lot_funds", price=cfg.lottery_price, balance=(await db.get_user(user["id"]))["balance"])
            else:
                big = prize >= BIG_PRIZE
                text = t("lot_win", name=name, prize=prize, fire=" 🔥" if big else "", n=n,
                         limit=cfg.lottery_daily_limit) if prize else t(
                    "lot_lose", name=name, n=n, limit=cfg.lottery_daily_limit)
                if in_group:
                    try:
                        await message.delete()
                    except Exception:
                        pass
                    sent = await bot.send_message(message.chat.id, text)
                    if not big:
                        schedule_delete(sent, SHOW_SECONDS)
                else:
                    await message.answer(text)
                return
        # отказ: в группе коротко и с удалением, в личке — обычным ответом
        if in_group:
            try:
                await message.delete()
            except Exception:
                pass
            sent = await bot.send_message(message.chat.id, f"{name}: {text}")
            schedule_delete(sent, REPLY_TTL)
        else:
            await message.answer(text)

    return router
