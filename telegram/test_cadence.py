#!/usr/bin/env python3
"""Cadence rules: 15-minute slots, 90-minute coupons, 45-minute AliExpress, campaign priority.

Run: python3 telegram/test_cadence.py
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hourly  # noqa: E402
import merge_state  # noqa: E402
import schedule as sched  # noqa: E402

RIYADH = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 11, 18, 0, tzinfo=RIYADH)
CFG = {
    "min_gap_minutes": 15,
    "coupon_cooldown_minutes": 90,
    "aliexpress_min_gap_minutes": 45,
    "campaign_reminder_gap_minutes": 180,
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
        self.assertEqual(cfg["coupon_cooldown_minutes"], 90)
        self.assertEqual(cfg["aliexpress_min_gap_minutes"], 45)
        self.assertEqual(cfg["campaign_reminder_gap_minutes"], 180)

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
        self.assertEqual(
            cfg["profiles"]["weekday"],
            [
                ["07:00", "09:00", 30],
                ["09:00", "12:00", 20],
                ["12:00", "14:00", 15],
                ["14:00", "17:00", 20],
                ["17:00", "20:00", 15],
                ["20:00", "23:30", 15],
                ["23:30", "24:30", 15],
                ["24:30", "25:30", 20],
            ],
        )
        self.assertEqual(cfg["profiles"]["friday"][0], ["10:00", "11:30", 20])
        self.assertEqual(cfg["profiles"]["saturday"][-1], ["25:00", "25:30", 20])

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

    def test_reminder_beats_coupon_when_its_gap_has_elapsed(self):
        live = self.campaign("sale-1")
        announced = NOW - timedelta(minutes=180)
        decision = plan(
            active=[live],
            posted_ids={"sale-1"},
            last_event_ts={"sale-1": announced},
            last_post_ts=announced,
            slots=ledger({"kind": "coupon", "ts": at(200)}),
        )
        self.assertEqual(decision["action"], "reminder")
        self.assertEqual(decision["campaign"]["event_id"], "sale-1")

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
        chosen = hourly.pick_reminder(
            [newer, older],
            {"older", "newer"},
            {
                "older": NOW - timedelta(minutes=300),
                "newer": NOW - timedelta(minutes=200),
            },
            NOW,
            180,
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


if __name__ == "__main__":
    unittest.main()
