import random

from suitbot import lottery
from test_tournament import CFG, run_with_db


def test_hour_tickets_numbering_limit_and_draw(tmp_path):
    async def body(db):
        for uid in (1, 2, 3):
            await db.ensure_user(uid, f"u{uid}", 1000)
        assert await db.buy_hour_tickets(1, 100, 2, "r1", 3) == ("ok", [1, 2])
        assert await db.buy_hour_tickets(2, 100, 1, "r1", 3) == ("ok", [3])
        assert (await db.buy_hour_tickets(1, 100, 2, "r1", 3))[0] == "limit"
        assert (await db.buy_hour_tickets(3, 5000, 1, "r1", 3))[0] == "funds"
        assert await db.hour_round("r1") == {"tickets": 3, "pool": 300, "players": 2}
        assert await db.hour_pending_rounds("r2") == ["r1"]
        res = await db.hour_draw("r1", 0.1, 0, (50, 30, 20), random.Random(3))
        # игроков двое: доли 50 и 30 пересчитываются на двоих, всего 270
        assert res["prize"] == 270 and [w["prize"] for w in res["winners"]] == [169, 101]
        assert len({w["user"] for w in res["winners"]}) == 2
        assert await db.hour_draw("r1", 0.1, 0) is None
        assert await db.hour_pending_rounds("r2") == []
        assert (await db.hour_stats())["house"] == 30

    run_with_db(tmp_path, body)


def test_hour_draw_with_one_player_refunds(tmp_path):
    async def body(db):
        await db.ensure_user(1, "a", 1000)
        await db.buy_hour_tickets(1, 100, 3, "r1", 10)
        assert (await db.get_user(1))["balance"] == 700
        res = await db.hour_draw("r1", 0.1, 0)
        assert res["winners"] == [] and (await db.get_user(1))["balance"] == 1000

    run_with_db(tmp_path, body)


def test_hour_draw_animation_and_ticket_command(tmp_path):
    import asyncio
    from aiogram import Bot, Dispatcher
    from suitbot.access import SubscriptionChecker
    from test_quick import Session, command

    class Rec(Session):
        async def make_request(self, bot, method, timeout=None):
            if type(method).__name__ == "EditMessageText":
                self.calls.append(("EditMessageText", method.chat_id, method.text))
                return True
            return await super().make_request(bot, method, timeout)

    async def body(db):
        session = Rec()
        bot = Bot("1:a", session=session)
        await db.set_state("main_chat", "-100")
        await db.ensure_user(7, "Руслан", 1000)
        await db.ensure_user(8, "Алишер", 1000)
        dp = Dispatcher()
        dp.include_router(lottery.build_router(CFG, db, lambda u: db.ensure_user(u.id, u.first_name, 500),
                                                SubscriptionChecker(CFG)))
        await dp.feed_update(bot, command("/ticket 2"))  # от Руслана (id 7)
        await asyncio.sleep(0)
        sent = [c[2] for c in session.calls if c[0] == "SendMessage"]
        assert "№1, №2" in sent[0] and "банк 200" in sent[0]
        round_ = lottery.hour_round(CFG, __import__("time").time())
        await db.buy_hour_tickets(8, 100, 1, round_, 10)
        res = await lottery.run_hour_draw(CFG, db, bot, round_, random.Random(1), pause=0)
        edits = [c[2] for c in session.calls if c[0] == "EditMessageText"]
        assert len(edits) == 5 + len(res["winners"]) and res["winners"][0]["name"] in edits[-1]
        assert "🥇" in edits[-1] and "🥈" in edits[-1] and "🥈" not in edits[-3]

    run_with_db(tmp_path, body)


def test_hour_three_places_split_pool(tmp_path):
    async def body(db):
        for uid in (1, 2, 3, 4):
            await db.ensure_user(uid, f"u{uid}", 10_000)
        for uid, n in ((1, 5), (2, 3), (3, 1), (4, 1)):
            await db.buy_hour_tickets(uid, 100, n, "r1", 10)
        res = await db.hour_draw("r1", 0.1, 0, (50, 30, 20), random.Random(2))
        assert [w["prize"] for w in res["winners"]] == [450, 270, 180]  # банк 1000 − 10%
        assert len({w["user"] for w in res["winners"]}) == 3
        assert (await db.hour_stats())["house"] == 100

    run_with_db(tmp_path, body)


def test_news_text_mentions_command_and_seed(tmp_path):
    async def body(db):
        text = await lottery.news_text(CFG, db)
        assert "/ticket" in text and "50%" in text and "30%" in text and "20%" in text
        await db.set_state("hour_seed", "100000")
        assert "100 000" in await lottery.news_text(CFG, db)

    run_with_db(tmp_path, body)
