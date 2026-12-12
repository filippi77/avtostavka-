"""Быстрые команды ставок в меню «/» чата.

/hearts, /player, /p1, /over… — ставка на ближайшую открытую игру суммой и
кошельком, которые игрок выбрал на карточке. Чтобы не засорять чат, бот
удаляет сообщение с командой (нужно право удалять сообщения), а ответ шлёт
игроку в личку. Если личка с ботом ещё не открыта — отвечает в чате и через
несколько секунд удаляет ответ.

Здесь же — списки команд для меню: в группах быстрые ставки, в личке — кабинет.
"""

import asyncio
import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats, Message

from . import activity, betting, cards
from .access import SubscriptionChecker
from .config import Config
from .db import DB
from .i18n import t

log = logging.getLogger(__name__)

REPLY_TTL = 8  # секунд живёт ответ в чате, если в личку написать нельзя

# команда → (тип ставки, выбор)
BACCARAT = {
    "spades": ("suit", "♠"), "clubs": ("suit", "♣"), "hearts": ("suit", "♥"), "diamonds": ("suit", "♦"),
    "player": ("side", "P"), "banker": ("side", "B"), "tie": ("side", "T"),
    "deal": ("cards", "22"),  # раздача: у игрока и банкира по 2 карты
}
PENALTY = {"p1": ("win", "1"), "p2": ("win", "2"), "over": ("total", "O"), "under": ("total", "U")}


def quick_bets(cfg: Config) -> dict[str, tuple[str, str]]:
    return PENALTY if cfg.game == "penalty" else BACCARAT


async def set_commands(cfg: Config, bot: Bot) -> None:
    """Меню «/»: в группах — быстрые ставки, в личке — кабинет. Вызывается при запуске и смене языка."""
    group = [BotCommand(command=name, description=t(f"cmd_{name}")) for name in quick_bets(cfg)]
    group += [BotCommand(command="stake", description=t("cmd_stake")), BotCommand(command="duel", description=t("cmd_duel")), BotCommand(command="top", description=t("cmd_top"))]
    private = [BotCommand(command=name, description=t(f"cmd_{name}"))
               for name in ("start", "balance", "shop", "bonus", "spin", "tournament", "active", "help")]
    try:
        await bot.set_my_commands(group, scope=BotCommandScopeAllGroupChats())
        await bot.set_my_commands(private, scope=BotCommandScopeAllPrivateChats())
    except Exception:
        log.exception("set_my_commands failed")


async def next_game(cfg: Config, db: DB) -> int | None:
    """Ближайшая игра, на которую ещё принимаются ставки."""
    last = await db.last_game()
    return None if last is None else last % cfg.game_number_wrap + 1


async def _delete_later(message: Message, delay: int) -> None:
    await asyncio.sleep(delay)
    try:
        await message.delete()
    except Exception:
        pass


_pending: set[asyncio.Task] = set()


def schedule_delete(message: Message, delay: int) -> None:
    """Удалить сообщение через delay секунд (ссылку на задачу держим, чтобы её не собрал GC)."""
    task = asyncio.create_task(_delete_later(message, delay))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


def bet_line(user, game: int, kind: str, pick: str, amount: int, tournament_bet: bool, info: dict | None = None) -> str:
    """«#N657 · Yurii · ♥ Черви · 💰 100» — подтверждение ставки в чате."""
    cup = "🏆 " if tournament_bet else "💰 "
    return f"<b>#N{game}</b> · {escape(user['name'])} · {betting.describe_pick(kind, pick, info)} · {cup}{amount}"


def build_router(cfg: Config, db: DB, ensure_user, subs: SubscriptionChecker) -> Router:
    router = Router()

    @router.message(Command(*quick_bets(cfg)), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}), F.from_user,
                    ~F.sender_chat)
    async def on_quick_bet(message: Message, bot: Bot) -> None:
        name = message.text.split()[0].lstrip("/").split("@")[0].lower()
        kind, pick = quick_bets(cfg)[name]
        user = await ensure_user(message.from_user)
        # «/hearts 500» — ставка на эту сумму; без числа берётся сумма с кнопок или из /stake.
        words = (message.text or "").split()[1:]
        amount = int(words[0]) if words and words[0].isdigit() else user["pref_stake"]

        game = await next_game(cfg, db)
        placed = None  # строка для чата, если ставка принята
        if not await subs.is_subscribed(bot, user["id"]):
            text = subs.alert()
        elif game is None:
            text = t("bet_no_games")
        else:
            tournament_bet = user["pref_wallet"] == "tour" and cfg.tournament_enabled \
                and await db.active_tournament() is not None
            try:
                text = await betting.place(cfg, db, user["id"], message.chat.id, game, kind, pick,
                                           amount, tournament_bet)
                shown = pick
                info = None
                if kind in ("win", "total"):  # у пенальти выбор «ТБ» дополняется линией из поста
                    shown, _, info = await betting.penalty_coef(cfg, db, game, kind, pick)
                placed = bet_line(user, game, kind, shown, amount, tournament_bet, info)
                await activity.add(cfg, db, user["id"], activity.POINTS_BET)
                await cards.refresh(cfg, db, bot, game, message.chat.id)
            except betting.BetError as e:
                text = str(e)

        try:
            await message.delete()  # команду из чата убираем, чтобы не мешала
        except Exception:
            pass
        if placed:
            # Коротко показываем в чате, кто на что поставил: № игры, масть или исход, сумма.
            try:
                await bot.send_message(message.chat.id, placed)
                return
            except Exception:
                log.exception("failed to post bet line to %s", message.chat.id)
        try:
            await bot.send_message(user["id"], text)
        except Exception:
            # Личку с ботом игрок ещё не открывал — коротко отвечаем в чате и убираем ответ.
            reply = await bot.send_message(message.chat.id, f"{escape(message.from_user.first_name)}: {text}")
            asyncio.create_task(_delete_later(reply, REPLY_TTL))

    @router.message(Command("stake"), F.from_user, ~F.sender_chat)
    async def on_stake_cmd(message: Message, command: CommandObject) -> None:
        """/stake 500 — запомнить сумму для быстрых команд и кнопок."""
        user = await ensure_user(message.from_user)
        arg = (command.args or "").strip()
        if not arg.isdigit() or not cfg.min_bet <= int(arg) <= cfg.vip_max_bet:
            text = t("stake_usage", min=cfg.min_bet, max=cfg.max_bet, cur=user["pref_stake"])
        else:
            await db.set_pref(user["id"], stake=int(arg))
            text = t("stake_set", stake=int(arg))
        if message.chat.type != ChatType.PRIVATE:
            try:
                await message.delete()
            except Exception:
                pass
        reply = await message.bot.send_message(message.chat.id, f"{escape(message.from_user.first_name)}: {text}")
        if message.chat.type != ChatType.PRIVATE:
            schedule_delete(reply, REPLY_TTL)

    return router
