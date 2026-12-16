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
from aiogram.types import (
    BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats, KeyboardButton, Message,
    ReplyKeyboardMarkup, ReplyKeyboardRemove,
)

from . import activity, betting, cards
from .access import SubscriptionChecker
from .config import Config
from .db import DB
from .i18n import t
from .parser import SUITS, suit_emoji

log = logging.getLogger(__name__)

REPLY_TTL = 8  # секунд живёт ответ в чате, если в личку написать нельзя

# команда → (тип ставки, выбор)
BACCARAT = {
    "spades": ("suit", "♠"), "clubs": ("suit", "♣"), "hearts": ("suit", "♥"), "diamonds": ("suit", "♦"),
    "player": ("side", "P"), "banker": ("side", "B"), "tie": ("side", "T"),
    "deal": ("cards", "22"),  # раздача: у игрока и банкира по 2 карты
    "t23": ("cards", "23"),   # тотал карт: у игрока 2, у банкира 3
    "t32": ("cards", "32"),   # тотал карт: у игрока 3, у банкира 2
    "t33": ("cards", "33"),   # тотал карт: у обоих по 3
}
PENALTY = {"p1": ("win", "1"), "p2": ("win", "2"), "over": ("total", "O"), "under": ("total", "U")}


def quick_bets(cfg: Config) -> dict[str, tuple[str, str]]:
    return PENALTY if cfg.game == "penalty" else BACCARAT


async def set_commands(cfg: Config, bot: Bot) -> None:
    """Меню «/»: в группах — быстрые ставки, в личке — кабинет. Вызывается при запуске и смене языка."""
    group = [BotCommand(command=name, description=t(f"cmd_{name}")) for name in quick_bets(cfg)]
    group += [BotCommand(command="stake", description=t("cmd_stake")), BotCommand(command="ticket", description=t("cmd_ticket")), BotCommand(command="rep", description=t("cmd_rep")), BotCommand(command="duel", description=t("cmd_duel")), BotCommand(command="top", description=t("cmd_top"))]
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


KEY_STAKES = (100, 200, 500, 1000)


MARK = "\u2060"  # невидимый знак: обычное «♥️» в чате не станет ставкой


def key_labels(cfg: Config) -> dict[str, tuple]:
    """Подписи кнопок клавиатуры → что делать: (тип, выбор) для ставки или ("stake", сумма)."""
    labels = {f"💰 {x}": ("stake", x) for x in KEY_STAKES}
    for name, (kind, pick) in quick_bets(cfg).items():
        if kind == "suit":
            labels[key_text(pick)] = (kind, pick)
    return labels


def key_text(suit: str) -> str:
    return suit_emoji(suit) + MARK


def reply_keyboard(cfg: Config) -> ReplyKeyboardMarkup:
    """Минимум: четыре масти и ряд сумм. Игрок может свернуть её значком клавиатуры в поле ввода."""
    suits = [KeyboardButton(text=key_text(s)) for s in SUITS]
    stakes = [KeyboardButton(text=f"💰 {x}") for x in KEY_STAKES]
    return ReplyKeyboardMarkup(keyboard=[suits, stakes], resize_keyboard=True, is_persistent=True,
                               input_field_placeholder=t("keys_placeholder"))


async def show_keyboard(cfg: Config, bot: Bot, chat_id: int) -> None:
    await bot.send_message(chat_id, t("keys_shown"), reply_markup=reply_keyboard(cfg))


async def hide_keyboard(bot: Bot, chat_id: int) -> None:
    await bot.send_message(chat_id, t("keys_hidden"), reply_markup=ReplyKeyboardRemove())


def bet_line(user, game: int, kind: str, pick: str, amount: int, tournament_bet: bool, info: dict | None = None,
             left: int | None = None) -> str:
    """«#N657 · Yurii · ♥ Черви · 💰 100 · 🏦 4 900» — подтверждение ставки в чате."""
    cup = "🏆 " if tournament_bet else "💰 "
    line = f"<b>#N{game}</b> · {escape(user['name'])} · {betting.describe_pick(kind, pick, info)} · {cup}{amount}"
    if left is not None:  # сколько осталось в банке игрока после ставки
        line += f" · 🏦 {left:,}".replace(",", " ")
    return line


def build_router(cfg: Config, db: DB, ensure_user, subs: SubscriptionChecker) -> Router:
    router = Router()

    @router.message(Command(*quick_bets(cfg)), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}), F.from_user,
                    ~F.sender_chat)
    async def on_quick_bet(message: Message, bot: Bot) -> None:
        name = message.text.split()[0].lstrip("/").split("@")[0].lower()
        kind, pick = quick_bets(cfg)[name]
        # «/hearts 500» — ставка на эту сумму; без числа берётся сумма с кнопок или из /stake.
        words = (message.text or "").split()[1:]
        await quick_bet(message, bot, kind, pick, int(words[0]) if words and words[0].isdigit() else None)

    async def quick_bet(message: Message, bot: Bot, kind: str, pick: str, amount: int | None) -> None:
        user = await ensure_user(message.from_user)
        amount = amount or user["pref_stake"]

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
                if tournament_bet:
                    left = (await db.get_entry((await db.active_tournament())["id"], user["id"]))["balance"]
                else:
                    left = (await db.get_user(user["id"]))["balance"]
                placed = bet_line(user, game, kind, shown, amount, tournament_bet, info, left)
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

    in_group = F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP})

    @router.message(in_group, F.from_user, ~F.sender_chat, F.text.func(lambda x: x in key_labels(cfg)))
    async def on_key(message: Message, bot: Bot) -> None:
        """Нажатие кнопки клавиатуры под полем ввода — то же, что команда."""
        action = key_labels(cfg)[message.text]
        if action[0] == "stake":
            user = await ensure_user(message.from_user)
            await db.set_pref(user["id"], stake=action[1])
            try:
                await message.delete()
            except Exception:
                pass
            reply = await bot.send_message(message.chat.id, f"{escape(message.from_user.first_name)}: "
                                           + t("stake_set", stake=action[1]))
            schedule_delete(reply, REPLY_TTL)
            return
        await quick_bet(message, bot, action[0], action[1], None)

    @router.message(Command("keys"), in_group, F.from_user.id.in_(cfg.admins))
    async def on_keys(message: Message, bot: Bot) -> None:
        await show_keyboard(cfg, bot, message.chat.id)

    @router.message(Command("nokeys"), in_group, F.from_user.id.in_(cfg.admins))
    async def on_nokeys(message: Message, bot: Bot) -> None:
        await hide_keyboard(bot, message.chat.id)

    return router
