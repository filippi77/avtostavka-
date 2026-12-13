"""Лотерея за фишки: /lottery — билет с мгновенным призом и участием в главном розыгрыше дня.

Фишки не выводятся, поэтому это игра на виртуальной валюте. Билет списывает LOTTERY_PRICE,
мгновенный приз берётся по таблице LOTTERY_PRIZES, а сам билет попадает в розыгрыш
призы LOTTERY_PLACES (1-е, 2-е, 3-е место), которые бот разыгрывает раз в сутки (в LOTTERY_DRAW_HOUR по TOURNAMENT_TZ).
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
from aiogram.filters import Command, CommandObject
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


def hour_round(cfg: Config, now: float) -> str:
    """Тираж, в который попадёт билет, купленный сейчас: текущий час по TOURNAMENT_TZ."""
    return datetime.fromtimestamp(now, zone(cfg.tournament_tz)).strftime("%Y-%m-%dT%H")


async def hour_on(cfg: Config, db: DB) -> bool:
    return await db.get_state("hour_lottery_enabled", "1" if cfg.hour_lottery_enabled else "0") == "1"


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


async def run_hour_draw(cfg: Config, db: DB, bot: Bot, round_: str, rnd=None, pause: float = 1.3) -> dict | None:
    """Проводит тираж часа и показывает «барабан» в чате: сообщение несколько раз меняется,
    затем выпадает номер, ник победителя и сумма."""
    result = await db.hour_draw(round_, cfg.hour_rake, cfg.hour_seed, rnd)
    if result is None:
        return None
    rnd = rnd or random.SystemRandom()
    chat = await db.get_state("main_chat")
    if not chat:
        return result
    chat = int(chat)
    head = t("hr_head", tickets=result["tickets"], players=result["players"], pool=fmt(result["pool"]))
    try:
        if result["winner"] is None:
            await bot.send_message(chat, t("hr_cancel", tickets=result["tickets"]))
            return result
        msg = await bot.send_message(chat, head + "\n\n" + t("hr_spin", nums="· · ·"))
        pool_nums = result["all"]
        for _ in range(5):
            await asyncio.sleep(pause)
            shown = " · ".join(f"<b>№{rnd.choice(pool_nums)}</b>" for _ in range(3))
            await bot.edit_message_text(head + "\n\n" + t("hr_spin", nums=shown), chat_id=chat, message_id=msg.message_id)
        await asyncio.sleep(pause)
        await bot.edit_message_text(
            head + "\n\n" + t("hr_win", num=result["num"], name=escape(result["name"]), prize=fmt(result["prize"])),
            chat_id=chat, message_id=msg.message_id)
    except Exception:
        log.exception("failed to show the hourly draw in %s", chat)
    if result["winner"] is not None:
        try:
            await bot.send_message(result["winner"], t("hr_win_dm", num=result["num"], prize=fmt(result["prize"])))
        except Exception:
            pass
    return result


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


MEDALS = ("🥇", "🥈", "🥉")


async def announce_draw(cfg: Config, db: DB, bot: Bot, day: str) -> None:
    result = await db.lottery_draw(day, cfg.lottery_places)
    if result is None:
        return
    if not result["winners"]:
        text = t("lot_draw_none")
    else:
        lines = "\n".join(f"{MEDALS[w['place'] - 1] if w['place'] <= 3 else w['place']} <b>{escape(w['name'])}</b> — {fmt(w['prize'])}"
                          for w in result["winners"])
        text = t("lot_draw_win", total=fmt(result["prize"]), lines=lines, tickets=result["tickets"],
                 players=result["players"], hour=cfg.lottery_draw_hour)
    chat = await db.get_state("main_chat")
    if chat:
        try:
            await bot.send_message(int(chat), text)
        except Exception:
            log.exception("failed to announce lottery draw to %s", chat)
    for w in result["winners"]:
        try:
            await bot.send_message(w["user"], t("lot_draw_dm", place=w["place"], prize=fmt(w["prize"])))
        except Exception:
            pass  # личку с ботом игрок мог не открыть


async def loop(cfg: Config, db: DB, bot: Bot) -> None:
    while True:
        try:
            now = time.time()
            local = datetime.fromtimestamp(now, zone(cfg.tournament_tz))
            if local.hour >= cfg.lottery_draw_hour and await lottery_on(cfg, db):
                await announce_draw(cfg, db, bot, local.strftime("%Y-%m-%d"))
            # часовой тираж: разыгрываем все закончившиеся часы с билетами (даже если бот простоял)
            for round_ in await db.hour_pending_rounds(hour_round(cfg, now)):
                await run_hour_draw(cfg, db, bot, round_)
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
                shown = ", ".join(f"№{n}" for n in nums)
                text = t("tk_ok", name=name, nums=shown, tickets=info["tickets"], pool=fmt(info["pool"]),
                         left=(await db.get_user(user["id"]))["balance"])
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
