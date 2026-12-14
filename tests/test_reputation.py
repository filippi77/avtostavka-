import asyncio
import datetime
import time

from aiogram import Bot, Dispatcher
from aiogram.types import Update

from suitbot import reputation
from test_quick import Session
from test_tournament import CFG, run_with_db


def test_is_thanks():
    for ok in ("+", "++", "спасибо", "Спасибо!", "спс", "большое спасибо", "rahmat", "👍 спасибо тебе"):
        assert reputation.is_thanks(ok), ok
    for bad in ("", "плюс", "+ 100 на красное", "я не говорил спасибо ему вчера на ночь точно", "ставлю пики", "спасибо " * 20):
        assert not reputation.is_thanks(bad), bad


def old(db, uid, name):
    async def go():
        await db.ensure_user(uid, name, 1000)
        await db.conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (int(time.time()) - 5 * 86400, uid))
        await db.conn.commit()
    return go()


def test_give_rep_rules(tmp_path):
    async def body(db):
        for uid in (1, 2, 3, 4, 5):
            await old(db, uid, f"u{uid}")
        await db.ensure_user(9, "fresh", 1000)  # только что пришёл
        args = dict(chat_id=-1, reward=1000, daily_give=3, daily_receive=2, pair_hours=24, min_days=1)
        assert await db.give_rep(1, 1, **args) == ("self", 0)
        assert await db.give_rep(9, 1, **args) == ("new", 0)
        assert await db.give_rep(1, 2, **args) == ("ok", 1000)
        assert (await db.get_user(2))["balance"] == 2000
        assert await db.give_rep(1, 2, **args) == ("pair", 0)  # одного и того же — раз в сутки
        assert await db.give_rep(3, 2, **args) == ("ok", 1000)
        assert await db.give_rep(4, 2, **args) == ("ok", 0)  # репутация засчитана, но лимит фишек на сегодня исчерпан
        assert (await db.get_user(2))["balance"] == 3000 and await db.rep_total(2) == 3
        assert await db.give_rep(1, 3, **args) == ("ok", 1000)
        assert await db.give_rep(1, 4, **args) == ("ok", 1000)
        assert await db.give_rep(1, 5, **args) == ("giver_limit", 0)  # 3 плюса в сутки
        top = await db.rep_top()
        assert top[0]["name"] == "u2" and top[0]["rep"] == 3

    run_with_db(tmp_path, body)


def test_no_limits_by_default(tmp_path):
    async def body(db):
        await db.ensure_user(1, "a", 1000)
        await db.ensure_user(2, "b", 1000)
        for _ in range(10):  # один и тот же получатель, без лимитов и без возраста аккаунта
            assert await db.give_rep(1, 2, -1, 1000, 0, 0, 0, 0) == ("ok", 1000)
        assert (await db.get_user(2))["balance"] == 11_000 and await db.rep_total(2) == 10
        assert await db.give_rep(1, 1, -1, 1000, 0, 0, 0, 0) == ("self", 0)  # себе по-прежнему нельзя

    run_with_db(tmp_path, body)


def thanks_update(text, giver=7, target=8, bot_target=False, msg_id=20):
    return Update.model_validate({"update_id": msg_id, "message": {
        "message_id": msg_id, "date": datetime.datetime.now(), "text": text,
        "chat": {"id": -100, "type": "supergroup", "title": "Chat"},
        "from": {"id": giver, "is_bot": False, "first_name": f"u{giver}"},
        "reply_to_message": {
            "message_id": 10, "date": datetime.datetime.now(),
            "chat": {"id": -100, "type": "supergroup", "title": "Chat"},
            "from": {"id": target, "is_bot": bot_target, "first_name": f"u{target}"}, "text": "привет"},
    }})


def test_thanks_message_gives_reputation_and_chips(tmp_path):
    async def body(db):
        await old(db, 7, "u7")
        session = Session()
        bot = Bot("1:a", session=session)
        dp = Dispatcher()
        dp.include_router(reputation.build_router(CFG, db, lambda u: db.ensure_user(u.id, u.first_name, 500)))
        await dp.feed_update(bot, thanks_update("спасибо"))
        await asyncio.sleep(0)
        sent = [c[2] for c in session.calls if c[0] == "SendMessage"]
        assert len(sent) == 1 and "u8" in sent[0] and "+1000" in sent[0].replace(" ", "")
        assert (await db.get_user(8))["balance"] == 1500  # стартовые 500 + 1000
        await dp.feed_update(bot, thanks_update("+", msg_id=21))  # лимитов нет — засчитывается и повтор
        await dp.feed_update(bot, thanks_update("+", target=99, bot_target=True, msg_id=22))  # боту не засчитывается
        await asyncio.sleep(0)
        assert len([c for c in session.calls if c[0] == "SendMessage"]) == 2
        assert (await db.get_user(8))["balance"] == 2500

    run_with_db(tmp_path, body)
