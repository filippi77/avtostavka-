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


def test_daily_draw_once_and_weighted(tmp_path):
    async def body(db):
        await db.ensure_user(1, "a", 1000)
        await db.ensure_user(2, "b", 1000)
        for _ in range(3):
            await db.buy_lottery_ticket(1, 100, 0, "d1", 20)
        await db.buy_lottery_ticket(2, 100, 0, "d1", 20)
        before = (await db.get_user(1))["balance"], (await db.get_user(2))["balance"]
        res = await db.lottery_draw("d1", 100_000)
        assert res["tickets"] == 4 and res["players"] == 2 and res["winner"] in (1, 2)
        assert (await db.get_user(res["winner"]))["balance"] == before[res["winner"] - 1] + 100_000
        assert await db.lottery_draw("d1", 100_000) is None  # повторно не разыгрывается
        empty = await db.lottery_draw("d2", 100_000)
        assert empty["winner"] is None and empty["prize"] == 0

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
