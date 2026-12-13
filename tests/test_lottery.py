import random

from suitbot import lottery
from test_tournament import CFG, run_with_db


def test_pick_prize_table():
    prizes = ((10000, 8), (1000, 100), (500, 300), (200, 600), (100, 2000), (50, 4000))
    rnd = random.Random(1)
    n = 100_000
    total = sum(lottery.pick_prize(prizes, rnd) for _ in range(n))
    assert 0.78 < total / (n * 100) < 0.93  # возврат игрокам около 85%


def test_ticket_instant_prize_limit_and_funds(tmp_path):
    async def body(db):
        await db.ensure_user(1, "a", 250)
        assert await db.buy_lottery_ticket(1, 100, 500, "d1", 2) == ("ok", 1)
        assert (await db.get_user(1))["balance"] == 650  # −100 + 500
        assert await db.buy_lottery_ticket(1, 100, 0, "d1", 2) == ("ok", 2)
        assert await db.buy_lottery_ticket(1, 100, 0, "d1", 2) == ("limit", 2)
        await db.ensure_user(2, "b", 50)
        assert (await db.buy_lottery_ticket(2, 100, 0, "d1", 2))[0] == "funds"
        assert (await db.get_user(2))["balance"] == 50
        s = await db.lottery_stats()
        assert (s["tickets"], s["spent"], s["instant"]) == (2, 200, 500)

    run_with_db(tmp_path, body)


def test_daily_draw_three_places_distinct_players(tmp_path):
    async def body(db):
        for uid in (1, 2, 3, 4):
            await db.ensure_user(uid, f"u{uid}", 1000)
        for uid, n in ((1, 5), (2, 3), (3, 1), (4, 1)):
            for _ in range(n):
                await db.buy_lottery_ticket(uid, 100, 0, "d1", 20)
        res = await db.lottery_draw("d1", (50000, 30000, 20000), random.Random(2))
        users = [w["user"] for w in res["winners"]]
        assert len(users) == 3 and len(set(users)) == 3
        assert [w["prize"] for w in res["winners"]] == [50000, 30000, 20000] and res["prize"] == 100000
        assert await db.lottery_draw("d1", (50000,)) is None  # повторно не разыгрывается
        few = await db.lottery_draw("d2", (50000, 30000))  # билетов нет
        assert few["winners"] == [] and few["prize"] == 0
        await db.buy_lottery_ticket(1, 100, 0, "d3", 20)
        one = await db.lottery_draw("d3", (50000, 30000, 20000))
        assert [w["place"] for w in one["winners"]] == [1]  # мест не больше, чем игроков

    run_with_db(tmp_path, body)


def test_day_of_rolls_over_after_draw_hour():
    from dataclasses import replace
    from datetime import datetime, timezone
    cfg = replace(CFG, tournament_tz="UTC", lottery_draw_hour=22)
    before = datetime(2026, 12, 12, 21, 0, tzinfo=timezone.utc).timestamp()
    after = datetime(2026, 12, 12, 22, 30, tzinfo=timezone.utc).timestamp()
    assert lottery.day_of(cfg, before) == "2026-12-12"
    assert lottery.day_of(cfg, after) == "2026-12-13"


def test_lottery_command_posts_result_in_chat(tmp_path):
    import asyncio
    from aiogram import Bot, Dispatcher
    from suitbot.access import SubscriptionChecker
    from test_quick import Session, command

    async def body(db):
        session = Session()
        bot = Bot("1:a", session=session)
        dp = Dispatcher()
        dp.include_router(lottery.build_router(CFG, db, lambda u: db.ensure_user(u.id, u.first_name, 500),
                                                SubscriptionChecker(CFG)))
        await dp.feed_update(bot, command("/lottery"))
        await asyncio.sleep(0)
        posted = [c for c in session.calls if c[0] == "SendMessage"]
        assert len(posted) == 1 and posted[0][1] == -100 and "Руслан" in posted[0][2] and "билетов 1/20" in posted[0][2]
        assert ("DeleteMessage", -100, None) in session.calls
        assert (await db.lottery_stats())["tickets"] == 1  # билет куплен

    run_with_db(tmp_path, body)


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
        res = await db.hour_draw("r1", 0.1, 0, random.Random(3))
        assert res["prize"] == 270 and res["winner"] in (1, 2) and res["num"] in (1, 2, 3)
        assert (await db.get_user(res["winner"]))["balance"] >= 270 + 700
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
        assert res["winner"] is None and (await db.get_user(1))["balance"] == 1000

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
        assert len(edits) == 6 and "Выигрыш" in edits[-1] and res["name"] in edits[-1]

    run_with_db(tmp_path, body)
