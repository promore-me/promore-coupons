#!/usr/bin/env python3
"""Cadence rules: 15-minute slots, 60-minute coupons, 45-minute AliExpress, midday campaign reminders.

Run: python3 telegram/test_cadence.py
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hourly  # noqa: E402
import merge_state  # noqa: E402
import runner  # noqa: E402
import schedule as sched  # noqa: E402

RIYADH = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 11, 18, 0, tzinfo=RIYADH)
CFG = {
    "min_gap_minutes": 15,
    "coupon_cooldown_minutes": 90,
    "aliexpress_min_gap_minutes": 45,
    "campaign_reminder_window": ["12:00", "15:00"],
    "campaign_reminders_per_day": 1,
}


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def ledger(*rows) -> dict:
    posted = {}
    for i, row in enumerate(rows):
        posted[f"2026-12-11T{i:02d}:00"] = dict(row)
    return {"posted_slots": posted}


def plan(**kwargs):
    base = dict(
        now=NOW,
        cfg=CFG,
        due=True,
        slot_posted=False,
        last_post_ts=None,
        ignore_schedule=False,
        forced_kind=None,
        pending=None,
        active=[],
        posted_ids=set(),
        last_event_ts={},
        slots={"posted_slots": {}},
    )
    base.update(kwargs)
    return hourly.plan_post(**base)


def first_available(kinds, fresh: dict):
    """Same loop hourly.main uses: only the planned kinds are tried, in order."""
    for kind in kinds:
        if fresh.get(kind):
            return kind
    return None


class ScheduleTests(unittest.TestCase):
    def test_real_schedule_validates(self):
        cfg = sched.load_config()
        self.assertEqual(cfg["min_gap_minutes"], 15)
        self.assertEqual(cfg["coupon_cooldown_minutes"], 60)
        self.assertEqual(cfg["aliexpress_min_gap_minutes"], 45)
        self.assertEqual(cfg["campaign_reminder_window"], ["12:00", "15:00"])
        self.assertEqual(cfg["campaign_reminders_per_day"], 1)

    def test_no_window_faster_than_15_and_quiet_windows_remain(self):
        cfg = sched.load_config()
        seen = set()
        for name, rows in cfg["profiles"].items():
            for start, end, every in rows:
                seen.add(every)
                self.assertGreaterEqual(every, 15, f"{name} {start}-{end} every {every}")
                self.assertNotIn(every, (5, 10))
        self.assertIn(20, seen)
        self.assertIn(30, seen)
        self.assertIn(15, seen)

    def test_known_windows(self):
        cfg = sched.load_config()
        self.assertEqual(cfg["days"]["thu"], "weekday")
        self.assertNotIn("thursday", cfg["profiles"])
        self.assertEqual(
            cfg["profiles"]["weekday"],
            [
                ["08:00", "09:00", 30],
                ["09:00", "12:00", 20],
                ["12:00", "14:00", 15],
                ["14:00", "17:00", 20],
                ["17:00", "20:00", 15],
                ["20:00", "24:00", 15],
            ],
        )
        self.assertEqual(cfg["profiles"]["friday"][0], ["10:00", "11:30", 20])
        self.assertEqual(cfg["profiles"]["friday"][-1], ["20:00", "25:00", 15])
        self.assertEqual(cfg["profiles"]["saturday"][0], ["10:00", "13:00", 20])
        self.assertEqual(cfg["profiles"]["saturday"][-1], ["20:00", "25:00", 15])

    def test_slots_stay_inside_waking_hours(self):
        """Sun–Thu 08:00–24:00, Fri–Sat 10:00–25:00. No slot outside that."""
        cfg = sched.load_config()
        # 2026-12-11 is a Friday, so the 6th is Sunday and the 10th is Thursday.
        bounds = {
            date(2026, 12, 6): (8 * 60, 24 * 60),
            date(2026, 12, 7): (8 * 60, 24 * 60),
            date(2026, 12, 8): (8 * 60, 24 * 60),
            date(2026, 12, 9): (8 * 60, 24 * 60),
            date(2026, 12, 10): (8 * 60, 24 * 60),
            date(2026, 12, 11): (10 * 60, 25 * 60),
            date(2026, 12, 12): (10 * 60, 25 * 60),
        }
        self.assertEqual(date(2026, 12, 6).strftime("%a"), "Sun")
        self.assertEqual(date(2026, 12, 10).strftime("%a"), "Thu")
        self.assertEqual(date(2026, 12, 11).strftime("%a"), "Fri")
        for day, (start, end) in bounds.items():
            slots = sched.day_slots(cfg, day)
            self.assertGreater(len(slots), 0, day.isoformat())
            base = datetime(day.year, day.month, day.day, tzinfo=RIYADH)
            minutes = []
            for slot, every in slots:
                mins = (slot - base).total_seconds() / 60
                minutes.append(mins)
                self.assertGreaterEqual(mins, start, slot.isoformat())
                self.assertLess(mins, end, slot.isoformat())
                self.assertGreaterEqual(every, 15)
            self.assertEqual(minutes[0], start)
            self.assertLess(minutes[-1], end)
            self.assertGreater(end - minutes[-1], 0)
            opened = base + timedelta(minutes=start)
            closed = base + timedelta(minutes=end)
            self.assertTrue(sched.in_active_hours(cfg, opened), opened.isoformat())
            self.assertIsNotNone(sched.due_slot(cfg, opened))
            self.assertFalse(sched.in_active_hours(cfg, opened - timedelta(minutes=1)))
            self.assertIsNone(sched.due_slot(cfg, opened - timedelta(minutes=1)))
            self.assertFalse(sched.in_active_hours(cfg, closed))
            self.assertIsNone(sched.due_slot(cfg, closed))
            asleep = base + timedelta(hours=3)
            self.assertFalse(sched.in_active_hours(cfg, asleep), asleep.isoformat())
            self.assertIsNone(sched.window_at(cfg, asleep))
            self.assertIsNone(sched.due_slot(cfg, asleep))
            self.assertEqual(minutes[-1], end - 15)

        # Weekend evenings continue until 01:00. Thursday night stops at midnight.
        self.assertTrue(sched.in_active_hours(cfg, datetime(2026, 12, 12, 0, 45, tzinfo=RIYADH)))
        self.assertFalse(sched.in_active_hours(cfg, datetime(2026, 12, 12, 1, 0, tzinfo=RIYADH)))
        self.assertTrue(sched.in_active_hours(cfg, datetime(2026, 12, 13, 0, 45, tzinfo=RIYADH)))
        self.assertFalse(sched.in_active_hours(cfg, datetime(2026, 12, 13, 1, 0, tzinfo=RIYADH)))
        self.assertFalse(sched.in_active_hours(cfg, datetime(2026, 12, 11, 0, 30, tzinfo=RIYADH)))
        self.assertFalse(sched.in_active_hours(cfg, datetime(2026, 12, 10, 7, 59, tzinfo=RIYADH)))
        self.assertIsNone(sched.due_slot(cfg, datetime(2026, 12, 10, 3, 0, tzinfo=RIYADH)))
        self.assertIsNone(sched.due_slot(cfg, datetime(2026, 12, 11, 9, 59, tzinfo=RIYADH)))

    def test_counts_cover_every_slot(self):
        cfg = sched.load_config()
        for name, row in sched.counts(cfg).items():
            self.assertEqual(row["amazon"] + row["coupon"] + row["aliexpress"], row["slots"], name)
            self.assertGreater(row["slots"], 0)
            self.assertGreater(row["coupon"], 0)
            self.assertGreater(row["peak_slots"], 0)

    def test_rejects_ten_minute_window_and_off_grid_boundary(self):
        cfg = sched.load_config()
        fast = copy.deepcopy(cfg)
        fast["profiles"]["weekday"][2][2] = 10
        with self.assertRaises(ValueError):
            sched.validate(fast)
        off = copy.deepcopy(cfg)
        off["profiles"]["weekday"][0][0] = "07:10"
        with self.assertRaises(ValueError):
            sched.validate(off)


class CooldownTests(unittest.TestCase):
    def test_empty_ledger_tries_coupon_then_aliexpress_then_amazon(self):
        kinds = hourly.content_kinds({"posted_slots": {}}, NOW, CFG)
        self.assertEqual(kinds, ["coupon", "aliexpress", "amazon"])

    def test_coupon_blocked_until_90_minutes(self):
        almost = ledger({"kind": "coupon", "ts": at(89)})
        ready = ledger({"kind": "coupon", "ts": at(90)})
        self.assertNotIn("coupon", hourly.content_kinds(almost, NOW, CFG))
        self.assertEqual(hourly.content_kinds(ready, NOW, CFG)[0], "coupon")

    def test_aliexpress_blocked_until_45_minutes(self):
        recent_coupon = {"kind": "coupon", "ts": at(10)}
        almost = ledger(recent_coupon, {"kind": "aliexpress", "ts": at(44)})
        ready = ledger(recent_coupon, {"kind": "aliexpress", "ts": at(45)})
        self.assertNotIn("aliexpress", hourly.content_kinds(almost, NOW, CFG))
        self.assertEqual(hourly.content_kinds(almost, NOW, CFG), ["amazon"])
        self.assertEqual(hourly.content_kinds(ready, NOW, CFG), ["aliexpress", "amazon"])

    def test_no_fallback_into_a_kind_whose_cooldown_has_not_elapsed(self):
        slots = ledger({"kind": "coupon", "ts": at(30)}, {"kind": "aliexpress", "ts": at(10)})
        kinds = hourly.content_kinds(slots, NOW, CFG)
        self.assertEqual(kinds, ["amazon"])
        # Both drafts would succeed, and must still not be used.
        self.assertEqual(first_available(kinds, {"coupon": True, "aliexpress": True, "amazon": True}), "amazon")

    def test_fresh_coupon_and_aliexpress_fall_through_to_amazon(self):
        kinds = hourly.content_kinds({"posted_slots": {}}, NOW, CFG)
        self.assertEqual(first_available(kinds, {"coupon": False, "aliexpress": False, "amazon": True}), "amazon")
        self.assertEqual(first_available(kinds, {"coupon": False, "aliexpress": True, "amazon": True}), "aliexpress")

    def test_explicit_kind_is_alone(self):
        slots = ledger({"kind": "coupon", "ts": at(5)})
        self.assertEqual(hourly.content_kinds(slots, NOW, CFG, "coupon"), ["coupon"])
        self.assertEqual(hourly.content_kinds(slots, NOW, CFG, "amazon"), ["amazon"])
        self.assertEqual(hourly.content_kinds(slots, NOW, CFG, "aliexpress"), ["aliexpress"])

    def test_min_gap_is_a_full_15_minutes(self):
        last = NOW - timedelta(minutes=15) + timedelta(seconds=1)
        blocked = plan(last_post_ts=last)
        self.assertEqual(blocked["action"], "skip")
        self.assertEqual(blocked["reason"], "under the min gap")
        allowed = plan(last_post_ts=NOW - timedelta(minutes=15))
        self.assertEqual(allowed["action"], "content")


class CampaignTests(unittest.TestCase):
    def campaign(self, event_id="sale-1", source="amazon", start="2026-12-01T00:00:00+03:00", end="2026-12-20T00:00:00+03:00"):
        return hourly.normalize_campaign({
            "event_id": event_id,
            "source": source,
            "caption": f"<b>{event_id}</b>",
            "image_url": "https://example.com/a.jpg",
            "starts_at": start,
            "ends_at": end,
        })

    def test_new_pending_announcement_bypasses_gap_and_a_filled_slot(self):
        pending = self.campaign("amazon-wf")
        decision = plan(
            pending=pending,
            due=False,
            slot_posted=True,
            last_post_ts=NOW - timedelta(minutes=2),
        )
        self.assertEqual(decision["action"], "announce")
        self.assertTrue(decision["bypass_gap"])
        self.assertEqual(decision["campaign"]["event_id"], "amazon-wf")

    def test_announcement_waits_out_sleeping_hours(self):
        cfg = sched.load_config()
        pending = self.campaign("night-sale")
        asleep = datetime(2026, 12, 10, 3, 0, tzinfo=RIYADH)  # Thursday 03:00
        sleeping = plan(
            now=asleep,
            cfg=cfg,
            due=False,
            pending=pending,
            last_post_ts=asleep - timedelta(minutes=2),
            ignore_schedule=True,
        )
        self.assertEqual(sleeping["action"], "skip")
        self.assertEqual(sleeping["reason"], "outside active hours")
        self.assertFalse(sleeping["bypass_gap"])

        early_friday = datetime(2026, 12, 11, 9, 30, tzinfo=RIYADH)
        early = plan(now=early_friday, cfg=cfg, due=False, pending=pending, ignore_schedule=True)
        self.assertEqual(early["reason"], "outside active hours")

        after_close = datetime(2026, 12, 12, 1, 30, tzinfo=RIYADH)  # Saturday 01:30, past 25:00
        closed = plan(now=after_close, cfg=cfg, due=False, pending=pending)
        self.assertEqual(closed["reason"], "outside active hours")

        morning = datetime(2026, 12, 10, 8, 0, tzinfo=RIYADH)
        awake = plan(
            now=morning,
            cfg=cfg,
            due=True,
            pending=pending,
            last_post_ts=morning - timedelta(minutes=2),
        )
        self.assertEqual(awake["action"], "announce")
        self.assertTrue(awake["bypass_gap"])
        self.assertEqual(awake["campaign"]["event_id"], "night-sale")

        weekend_open = datetime(2026, 12, 11, 10, 0, tzinfo=RIYADH)
        opened = plan(
            now=weekend_open,
            cfg=cfg,
            due=True,
            pending=pending,
            last_post_ts=weekend_open - timedelta(minutes=1),
        )
        self.assertEqual(opened["action"], "announce")

    def test_runner_does_not_poll_campaigns_during_sleep(self):
        asleep = datetime(2026, 12, 10, 3, 0, tzinfo=RIYADH)
        secs, label = runner.seconds_until_next_wake(asleep)
        self.assertEqual(secs, float(runner.MAX_IDLE_SLEEP_SEC))
        self.assertNotIn("campaign", label)

        # Friday 18:05 is inside the window; the next slot is 18:15, so the
        # daytime campaign poll is what wakes the runner.
        awake = datetime(2026, 12, 11, 18, 5, tzinfo=RIYADH)
        secs, label = runner.seconds_until_next_wake(awake)
        self.assertEqual(secs, float(runner.CAMPAIGN_POLL_SEC))
        self.assertIn("campaign check", label)

        # Friday 08:00 is still asleep. Wake for the silent 09:02 pin, not a campaign.
        before_weekend = datetime(2026, 12, 11, 8, 0, tzinfo=RIYADH)
        secs, label = runner.seconds_until_next_wake(before_weekend)
        self.assertGreater(secs, runner.CAMPAIGN_POLL_SEC)
        self.assertNotIn("campaign", label)

    def test_same_event_id_is_not_announced_twice(self):
        pending = self.campaign("amazon-wf")
        decision = plan(
            pending=pending,
            posted_ids={"amazon-wf"},
            last_event_ts={"amazon-wf": NOW - timedelta(minutes=10)},
            last_post_ts=NOW - timedelta(minutes=10),
        )
        self.assertNotEqual(decision["action"], "announce")

    def test_explicit_kind_beats_a_pending_event(self):
        decision = plan(pending=self.campaign(), forced_kind="amazon", slots={"posted_slots": {}})
        self.assertEqual(decision["action"], "content")
        self.assertEqual(decision["kinds"], ["amazon"])

    def test_explicit_event_without_a_campaign_does_not_fall_through(self):
        decision = plan(forced_kind="event")
        self.assertEqual(decision["action"], "skip")
        self.assertEqual(decision["reason"], "no pending event")

    def test_aliexpress_campaign_announces_from_the_active_file(self):
        live = self.campaign("ali-1212", source="aliexpress")
        decision = plan(active=[live], last_post_ts=NOW - timedelta(minutes=1))
        self.assertEqual(decision["action"], "announce")
        self.assertEqual(decision["campaign"]["source"], "aliexpress")

    def test_future_active_campaign_waits_but_pending_does_not(self):
        future = self.campaign("later", start="2026-12-20T00:00:00+03:00", end="2026-12-25T00:00:00+03:00")
        waiting = plan(active=[future])
        self.assertEqual(waiting["action"], "content")
        forced = plan(pending=future, last_post_ts=NOW - timedelta(minutes=1))
        self.assertEqual(forced["action"], "announce")

    def test_reminder_beats_coupon_inside_the_midday_window(self):
        live = self.campaign("sale-1")
        now = datetime(2026, 12, 11, 13, 0, tzinfo=RIYADH)
        announced = datetime(2026, 12, 11, 9, 0, tzinfo=RIYADH)
        slots = {"posted_slots": {
            "ann": {"kind": "event", "event_id": "sale-1", "role": "announcement", "ts": announced.isoformat()},
            "deal": {"kind": "amazon", "ts": datetime(2026, 12, 11, 12, 30, tzinfo=RIYADH).isoformat()},
        }}
        decision = plan(
            now=now,
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": announced},
            last_post_ts=datetime(2026, 12, 11, 12, 30, tzinfo=RIYADH),
            slots=slots,
        )
        self.assertEqual(decision["action"], "reminder")
        self.assertEqual(decision["campaign"]["event_id"], "sale-1")
        evening = plan(
            now=NOW,
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": announced},
            last_post_ts=NOW - timedelta(minutes=30),
            slots=slots,
        )
        self.assertEqual(evening["action"], "content")

    def test_reminder_waits_for_four_non_campaign_posts_after_sleep(self):
        """Clock gap overnight is not enough, and a reminder cannot follow a campaign post."""
        ali = self.campaign("aliexpress-gift-season-2026-12-07", source="aliexpress")
        meem = self.campaign("meem-2026-meem20")
        slots = ledger(
            {"kind": "event", "event_id": "aliexpress-gift-season-2026-12-07", "ts": at(8 * 60)},
            {"kind": "event", "event_id": "meem-2026-meem20", "ts": at(20)},
        )
        waking = plan(
            active=[ali, meem],
            posted_ids={ali["event_id"], meem["event_id"]},
            last_event_ts={
                ali["event_id"]: NOW - timedelta(hours=8),
                meem["event_id"]: NOW - timedelta(minutes=20),
            },
            last_post_ts=NOW - timedelta(minutes=20),
            slots=slots,
        )
        self.assertEqual(waking["action"], "content")
        self.assertNotEqual(waking["kinds"][0], "event")

    def test_two_campaigns_do_not_remind_back_to_back(self):
        older = self.campaign("older")
        newer = self.campaign("newer")
        slots = ledger(
            {"kind": "event", "event_id": "older", "ts": at(400)},
            {"kind": "amazon", "ts": at(300)},
            {"kind": "coupon", "ts": at(240)},
            {"kind": "aliexpress", "ts": at(180)},
            {"kind": "amazon", "ts": at(100)},
            {"kind": "event", "event_id": "newer", "ts": at(20)},
        )
        decision = plan(
            active=[older, newer],
            posted_ids={"older", "newer"},
            last_event_ts={
                "older": NOW - timedelta(minutes=400),
                "newer": NOW - timedelta(minutes=20),
            },
            last_post_ts=NOW - timedelta(minutes=20),
            slots=slots,
        )
        self.assertEqual(decision["action"], "content")

    def test_one_deal_is_enough_for_the_midday_reminder(self):
        """The old 180-minute / 4-post gap is gone. One non-campaign post is enough at midday."""
        live = self.campaign("sale-1")
        now = datetime(2026, 12, 11, 12, 15, tzinfo=RIYADH)
        announced = datetime(2026, 12, 11, 9, 30, tzinfo=RIYADH)
        slots = {"posted_slots": {
            "ann": {"kind": "event", "event_id": "sale-1", "role": "announcement", "ts": announced.isoformat()},
            "deal": {"kind": "amazon", "ts": datetime(2026, 12, 11, 11, 0, tzinfo=RIYADH).isoformat()},
        }}
        decision = plan(
            now=now,
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": announced},
            last_post_ts=datetime(2026, 12, 11, 11, 0, tzinfo=RIYADH),
            slots=slots,
        )
        self.assertEqual(decision["action"], "reminder")

    def test_new_announcement_still_cuts_in_after_a_campaign_post(self):
        decision = plan(
            pending=self.campaign("brand-new"),
            slots=ledger({"kind": "event", "event_id": "old", "ts": at(2)}),
            posted_ids={"old"},
            last_event_ts={"old": NOW - timedelta(minutes=2)},
            last_post_ts=NOW - timedelta(minutes=2),
            due=False,
            slot_posted=True,
        )
        self.assertEqual(decision["action"], "announce")
        self.assertEqual(decision["campaign"]["event_id"], "brand-new")
        self.assertTrue(decision["bypass_gap"])

    def test_reminder_waits_out_179_minutes_and_the_15_minute_gap(self):
        live = self.campaign("sale-1")
        too_soon = plan(
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": NOW - timedelta(minutes=179)},
            last_post_ts=NOW - timedelta(minutes=179),
        )
        self.assertEqual(too_soon["action"], "content")
        self.assertEqual(too_soon["kinds"][0], "coupon")
        blocked = plan(
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": NOW - timedelta(minutes=200)},
            last_post_ts=NOW - timedelta(minutes=5),
        )
        self.assertEqual(blocked["action"], "skip")
        self.assertEqual(blocked["reason"], "under the min gap")

    def test_ended_campaign_is_not_reminded(self):
        ended = self.campaign("old", end="2026-12-01T00:00:00+03:00")
        decision = plan(
            active=[ended],
            posted_ids={"old"},
            last_event_ts={"old": NOW - timedelta(days=3)},
            last_post_ts=NOW - timedelta(hours=3),
        )
        self.assertEqual(decision["action"], "content")

    def test_oldest_due_campaign_is_the_one_reminded(self):
        older = self.campaign("older")
        newer = self.campaign("newer")
        slots = ledger(
            {"kind": "amazon", "ts": at(50)},
            {"kind": "coupon", "ts": at(40)},
            {"kind": "aliexpress", "ts": at(30)},
            {"kind": "amazon", "ts": at(20)},
        )
        midday = datetime(2026, 12, 11, 13, 0, tzinfo=RIYADH)
        chosen = hourly.pick_reminder(
            [newer, older],
            {"older", "newer"},
            {
                "older": midday - timedelta(minutes=300),
                "newer": midday - timedelta(minutes=200),
            },
            midday,
            slots,
            CFG,
        )
        self.assertEqual(chosen["event_id"], "older")

    def test_announcement_wins_over_a_due_reminder(self):
        live = self.campaign("old-sale")
        pending = self.campaign("new-sale")
        decision = plan(
            pending=pending,
            active=[live],
            posted_ids={"old-sale"},
            last_event_ts={"old-sale": NOW - timedelta(minutes=400)},
            last_post_ts=NOW - timedelta(minutes=400),
        )
        self.assertEqual(decision["action"], "announce")
        self.assertEqual(decision["campaign"]["event_id"], "new-sale")

    def test_slot_ledger_merge_keeps_campaigns_and_product_ids(self):
        a = {"posted_slots": {"2026-12-11T10:00": {"kind": "amazon", "ts": at(60)}}, "campaigns": {"sale-1": {"event_id": "sale-1", "ends_at": "2026-12-20T00:00:00+03:00"}}}
        b = {"posted_slots": {"2026-12-11T12:00": {"kind": "event", "event_id": "sale-1", "ts": at(30)}}, "campaigns": {"sale-2": {"event_id": "sale-2", "ends_at": "2026-12-21T00:00:00+03:00"}}}
        merged = merge_state.union_slots(a, b)
        self.assertEqual(set(merged["posted_slots"]), {"2026-12-11T10:00", "2026-12-11T12:00"})
        self.assertEqual(set(merged["campaigns"]), {"sale-1", "sale-2"})
        posted = merge_state.union_posted_list(
            [{"product_id": "100", "ts": "2026-12-11T10:00:00+03:00"}],
            [{"product_id": "100", "ts": "2026-12-11T10:00:00+03:00"}, {"product_id": "200", "ts": "2026-12-11T11:00:00+03:00"}],
        )
        self.assertEqual([row["product_id"] for row in posted], ["100", "200"])


class PublishFallbackTests(unittest.TestCase):
    def test_failed_aliexpress_send_falls_through_to_amazon(self):
        def draft(kind):
            if kind == "coupon":
                return {"ok": False, "error": "all coupon stores are within the cooldown"}
            if kind == "aliexpress":
                return {"ok": True, "kind": kind, "item": {"product_id": "1005010758608738", "text": "<b>x</b>"}}
            return {"ok": True, "kind": kind, "item": {"asin": "B012345678", "text": "deal"}}

        def send(kind, item):
            if kind == "aliexpress":
                return {"ok": False, "error": "HTTP 400: can't parse entities: Empty attribute name in the tag \"a\""}
            return {"ok": True, "message_id": 2595}

        out = hourly.attempt_content(["coupon", "aliexpress", "amazon"], draft, send, key="2026-12-12T10:40")
        self.assertEqual(out["action"], "post")
        self.assertEqual(out["kind"], "amazon")
        self.assertEqual(out["posted"]["message_id"], 2595)
        self.assertTrue(any("nothing fresh" in note and "coupon" in note for note in out["notes"]))
        self.assertTrue(any("error posting aliexpress" in note and "trying amazon" in note for note in out["notes"]))

    def test_every_draft_missing_skips_without_a_send(self):
        sent = []
        out = hourly.attempt_content(
            ["coupon", "aliexpress", "amazon"],
            lambda kind: {"ok": False, "error": "nothing fresh"},
            lambda kind, item: sent.append(kind) or {"ok": True},
            key="2026-12-12T11:00",
        )
        self.assertEqual(out["action"], "skip")
        self.assertEqual(sent, [])

    def test_dry_run_stops_at_the_first_draft_and_does_not_send(self):
        sent = []
        out = hourly.attempt_content(
            ["aliexpress", "amazon"],
            lambda kind: {"ok": True, "item": {"product_id": "1", "text": "t", "asin": "B0"}},
            lambda kind, item: sent.append(kind) or {"ok": True},
            key="2026-12-12T10:40",
            dry_run=True,
        )
        self.assertEqual(out["action"], "dry_run")
        self.assertEqual(out["kind"], "aliexpress")
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
