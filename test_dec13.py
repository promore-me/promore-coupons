#!/usr/bin/env python3
"""Dec 13 posting updates: Arabic conditions, ⃁, campaigns, social posts, AliExpress photos, coupons.

Run: python3 test_dec13.py
"""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "aliexpress"))
sys.path.insert(0, str(ROOT / "amazon-deals"))
sys.path.insert(0, str(ROOT / "coupons"))
sys.path.insert(0, str(ROOT / "telegram"))

import promo_ar  # noqa: E402
import campaign_banner  # noqa: E402
import hourly  # noqa: E402
import make_coupon_post as coupons  # noqa: E402
import make_post as amazon  # noqa: E402
import make_product_post as ali  # noqa: E402

RIYADH = timezone(timedelta(hours=3))
SAR = "\u20c1"
PAGE = "https://www.promore.me/p/discount-codes.html"


def _png_bytes(color=(20, 80, 60)) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (40, 30), color)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class ArabicConditionTests(unittest.TestCase):
    def test_known_english_conditions_become_arabic_with_the_riyal_sign(self):
        cases = {
            "On order over SAR 200, get SAR 30 off": f"خصم 30 {SAR} للطلبات فوق 200 {SAR}",
            "Get 20% off": "خصم 20%",
            "Get 15% off on orders over SAR 100": f"خصم 15% للطلبات فوق 100 {SAR}",
            "Up to SAR 50": f"حتى 50 {SAR}",
            "Up to 25%": "حتى 25%",
            "Min. spend SAR 100": f"حد أدنى للطلب 100 {SAR}",
            "Minimum cart value: SAR 80": f"حد أدنى للطلب 80 {SAR}",
            "New users only": "للمستخدمين الجدد فقط",
            "Valid until 31 December 2026": "ساري حتى 31 ديسمبر 2026",
            "Flat 20% off": "خصم ثابت 20%",
            "10% off on full price items": "خصم 10% على السعر الكامل",
        }
        for src, expect in cases.items():
            got = promo_ar.arabize_conditions(src)
            self.assertEqual(got, expect, src)
            self.assertNotIn("SAR", got)
            self.assertFalse(promo_ar.has_english_leak(got), got)

    def test_currency_tokens_in_prices_use_the_official_sign(self):
        self.assertEqual(promo_ar.replace_currency("خصم 30 ريال"), f"خصم 30 {SAR}")
        self.assertEqual(promo_ar.replace_currency("49 ر.س"), f"49 {SAR}")
        self.assertEqual(promo_ar.replace_currency("SAR 12"), f"12 {SAR}")
        brand = promo_ar.replace_currency("مسحوق ايريال 20 ريال")
        self.assertIn("ايريال", brand)
        self.assertIn(f"20 {SAR}", brand)
        self.assertNotIn(" 20 ريال", brand)
        mixed = promo_ar.replace_currency("Max cashback is AED / SAR 10")
        self.assertIn("AED", mixed)
        self.assertIn(f"10 {SAR}", mixed)
        self.assertNotIn("SAR", mixed)

    def test_format_amount_and_coupon_discount_line(self):
        self.assertEqual(promo_ar.format_amount(320), f"320 {SAR}")
        self.assertEqual(promo_ar.format_amount(19.5), f"19.5 {SAR}")
        line = coupons.discount_ar({"desc": "On order over SAR 200, get SAR 30 off", "terms": ""})
        self.assertEqual(line, f"خصم 30 {SAR} للطلبات فوق 200 {SAR}")
        self.assertNotIn("ريال", coupons.discount_ar({"desc": "5 SAR", "terms": ""}))

    def test_urls_are_not_rewritten(self):
        text = "Get 10% off https://example.com/SAR-deals"
        got = promo_ar.arabize_conditions(text)
        self.assertIn("https://example.com/SAR-deals", got)
        self.assertIn("خصم 10%", got)


class SocialProductTests(unittest.TestCase):
    def test_x_and_threads_follow_the_one_link_shape(self):
        kwargs = dict(
            store="amazon",
            title="سماعة ايربودز برو من ابل",
            url="https://www.amazon.sa/dp/B0TEST1234?tag=pmme06-21",
            price=320,
            was_price=635,
            promo_code="MEEM20",
            promo_note="خصم 20%",
            promo_until="31 ديسمبر",
            category="HEADPHONES",
            specs="سماعة الغاء ضوضاء، بطارية 30 ساعة",
            seed="fixed",
        )
        x = promo_ar.build_social_product(destination="x", **kwargs)
        threads = promo_ar.build_social_product(destination="threads", **kwargs)
        for text, limit, weighted in (
            (x, 280, True),
            (threads, 500, False),
        ):
            size = promo_ar.social_len(text) if weighted else len(text)
            self.assertLessEqual(size, limit, text)
            urls = re.findall(r"https?://\S+", text)
            self.assertEqual(urls, [kwargs["url"]], text)
            self.assertNotIn("t.me", text)
            self.assertNotIn("telegram.me", text)
            self.assertIn("للطلب من أمازون:", text)
            self.assertIn(f"وبدل 635 {SAR}، الحين بـ 320 {SAR} بس", text)
            self.assertIn("MEEM20", text)
            self.assertIn("البايو", text)
            self.assertRegex(text.split("للطلب من أمازون:")[0], r"وبدل")
            paragraph = text.split(kwargs["url"], 1)[1]
            self.assertIn("؟", paragraph)
            self.assertTrue(paragraph.strip().startswith("ت") or "؟" in paragraph)
        ali_text = ali.build_social(
            {
                "product_id": "100",
                "title": "حذاء رياضي خفيف",
                "url": "https://s.click.aliexpress.com/e/example",
                "price": 49,
                "original_price": 99,
                "promo_code": "ALI10",
                "promo_note": "Get 10% off",
            },
            destination="threads",
            seed="ali",
        )
        self.assertLessEqual(len(ali_text), 500)
        self.assertIn("للطلب من علي إكسبرس:", ali_text)
        self.assertEqual(len(re.findall(r"https?://\S+", ali_text)), 1)
        self.assertNotIn("t.me", ali_text)
        self.assertIn(SAR, ali_text)
        self.assertNotIn("Get 10%", ali_text)

    def test_hooks_rotate(self):
        base = dict(
            store="amazon",
            title="ساعة ذكية",
            url="https://www.amazon.sa/dp/B0TEST5678?tag=pmme06-21",
            price=199,
            was_price=299,
            destination="x",
        )
        hooks = {promo_ar.build_social_product(seed=i, **base).split("\n", 1)[0] for i in range(12)}
        self.assertGreaterEqual(len(hooks), 2)


class CampaignTests(unittest.TestCase):
    def campaign(self, **extra):
        row = {
            "event_id": "wf-amazon",
            "source": "amazon",
            "title": "الجمعة البيضاء",
            "caption": "On order over SAR 200, get SAR 30 off",
            "url": "https://www.amazon.sa/deals?tag=pmme06-21",
            "starts_at": "2026-12-01T00:00:00+03:00",
            "ends_at": "2026-12-31T23:00:00+03:00",
        }
        row.update(extra)
        return row

    def test_banner_is_a_jpeg_and_captions_open_with_the_required_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            amazon_path = campaign_banner.render(self.campaign(), Path(tmp) / "amazon.jpg")
            ali_path = campaign_banner.render(
                self.campaign(event_id="ali", source="aliexpress", title="موسم الهدايا"),
                Path(tmp) / "ali.jpg",
            )
            for path in (amazon_path, ali_path):
                data = Path(path).read_bytes()
                self.assertTrue(data.startswith(b"\xff\xd8"), path)
                self.assertGreater(len(data), 5000)
            self.assertNotEqual(Path(amazon_path).read_bytes(), Path(ali_path).read_bytes())

        announced = campaign_banner.build_caption(self.campaign(), "announcement")
        reminded = campaign_banner.build_caption(self.campaign(), "reminder")
        self.assertTrue(re.sub(r"^<[^>]+>", "", announced).startswith("بدأت عروض"))
        self.assertTrue(re.sub(r"^<[^>]+>", "", reminded).startswith("تذكير: العروض مستمرة"))
        for text in (announced, reminded):
            self.assertIn("اضغط هنا", text)
            self.assertIn(PAGE, text)
            self.assertIn(SAR, text)
            self.assertNotIn("On order over", text)
            self.assertNotIn("SAR", text)
            self.assertLessEqual(len(text), 1024)
            self.assertEqual(promo_ar._html_stack(text), [])

    def test_midday_window_is_once_per_campaign_and_not_back_to_back(self):
        now = datetime(2026, 12, 13, 13, 0, tzinfo=RIYADH)
        self.assertTrue(hourly.in_campaign_reminder_window(now, {}))
        self.assertTrue(hourly.in_campaign_reminder_window(datetime(2026, 12, 13, 12, 0, tzinfo=RIYADH), {}))
        self.assertTrue(hourly.in_campaign_reminder_window(datetime(2026, 12, 13, 15, 0, tzinfo=RIYADH), {}))
        self.assertFalse(hourly.in_campaign_reminder_window(datetime(2026, 12, 13, 11, 59, tzinfo=RIYADH), {}))
        self.assertFalse(hourly.in_campaign_reminder_window(datetime(2026, 12, 13, 15, 1, tzinfo=RIYADH), {}))
        live = hourly.normalize_campaign(self.campaign())
        announced = datetime(2026, 12, 13, 9, 0, tzinfo=RIYADH)
        slots = {"posted_slots": {
            "a": {"kind": "event", "event_id": "wf-amazon", "role": "announcement", "ts": announced.isoformat()},
            "b": {"kind": "amazon", "ts": datetime(2026, 12, 13, 12, 20, tzinfo=RIYADH).isoformat()},
        }}
        picked = hourly.pick_reminder([live], {"wf-amazon"}, {"wf-amazon": announced}, now, slots, {})
        self.assertEqual(picked["event_id"], "wf-amazon")
        slots["posted_slots"]["c"] = {
            "kind": "event", "event_id": "wf-amazon", "role": "reminder",
            "ts": datetime(2026, 12, 13, 12, 30, tzinfo=RIYADH).isoformat(),
        }
        again = hourly.pick_reminder(
            [live], {"wf-amazon"}, {"wf-amazon": announced},
            datetime(2026, 12, 13, 14, 0, tzinfo=RIYADH), slots, {},
        )
        self.assertIsNone(again)
        back = hourly.pick_reminder(
            [live], {"wf-amazon"}, {"wf-amazon": announced}, now,
            {"posted_slots": {"z": {"kind": "event", "event_id": "other", "role": "reminder", "ts": now.isoformat()}}},
            {},
        )
        self.assertIsNone(back)

    def test_product_posts_mention_the_sale_without_swapping_the_image(self):
        now = datetime(2026, 12, 13, 18, 0, tzinfo=RIYADH)
        campaigns = [
            self.campaign(),
            self.campaign(event_id="ali-gift", source="aliexpress", title="موسم علي", url="https://s.click.aliexpress.com/e/x"),
        ]
        product = {
            "product_id": "1",
            "title": "سماعة لاسلكية",
            "price": 49.0,
            "original_price": 99.0,
            "discount_percent": 50,
            "rating": 4.8,
            "orders": 2000,
            "url": "https://s.click.aliexpress.com/e/example",
            "image_url": "https://ae01.alicdn.com/kf/product.jpg",
        }
        text = ali.build_text(product, campaigns=campaigns)
        self.assertIn("عروض علي إكسبرس مستمرة", text)
        self.assertNotIn("الجمعة البيضاء", text)
        self.assertEqual(product["image_url"], "https://ae01.alicdn.com/kf/product.jpg")
        self.assertNotIn("campaign_", text)
        url = "https://www.amazon.sa/dp/B0TEST1234?tag=pmme06-21"
        tg = amazon.build_telegram_text("سماعة", 30, url, price=100, was_price=200, campaigns=campaigns)
        self.assertIn("عروض أمازون مستمرة", tg)
        self.assertIn("الجمعة البيضاء", tg)
        self.assertNotIn("موسم علي", tg)
        self.assertIn(url, tg)
        quiet = amazon.build_telegram_text("سماعة", 30, url, price=100, was_price=200, campaigns=[])
        self.assertNotIn("مستمرة", quiet)


class AliExpressPhotoTests(unittest.TestCase):
    def test_caption_stays_under_1024_and_keeps_price_and_link(self):
        url = "https://s.click.aliexpress.com/s/" + ("Ab3" * 40)
        product = {
            "title": "سماعة " + ("ممتازة " * 400),
            "price": 49,
            "original_price": 120,
            "discount_percent": 59,
            "rating": 4.8,
            "orders": 9000,
            "url": url,
            "promo_note": "On order over SAR 100, get SAR 15 off",
        }
        text = ali.build_text(product, campaigns=[])
        self.assertLessEqual(promo_ar.visible_len(text), 1024)
        self.assertIn(url, text)

        self.assertIn(SAR, text)
        self.assertIn(PAGE, text)
        self.assertIn("خصم 15", text)
        self.assertNotIn("On order over", text)
        self.assertEqual(promo_ar._html_stack(text), [])
        broken = "<b>عنوان طويل " + ("س" * 2000)
        fitted = promo_ar.fit_html_caption(broken + f'</b>\n<b>{SAR} 10</b>\n<a href="{url}">اضغط هنا</a>', 1024)
        self.assertLessEqual(promo_ar.visible_len(fitted), 1024)
        self.assertIn(url, fitted)
        self.assertIn(SAR, fitted)
        self.assertEqual(promo_ar._html_stack(fitted), [])

    def test_long_affiliate_link_keeps_full_caption(self):
        # Telegram does not count hidden href URLs; a 1.4k-char link must not strip the post.
        url = "https://s.click.aliexpress.com/s/" + ("A" * 1400)
        product = {"title": "وحدة تحكم ألعاب GameSir", "price": 173.32, "original_price": 1923.64,
                   "discount_percent": 91, "rating": 4.8, "orders": 9944, "url": url}
        text = ali.build_text(product, campaigns=[])
        self.assertIn("GameSir", text)
        self.assertIn("التقييم", text)
        self.assertIn(url, text)
        self.assertIn("discount-codes.html", text)

    def test_image_fallbacks_convert_to_jpeg(self):
        png = _png_bytes()
        calls = []

        class Resp:
            def __init__(self, data):
                self.data = data

            def read(self, n=-1):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def opener(req, timeout=25):
            calls.append(req.full_url)
            self.assertIn("Mozilla", req.get_header("User-agent") or "")
            if req.full_url.endswith("missing.jpg"):
                raise OSError("primary failed")
            return Resp(png)

        raw = {
            "image_url": "https://ae01.alicdn.com/kf/missing.jpg",
            "product_main_image_url": "https://ae01.alicdn.com/kf/fallback.png",
            "product_small_image_urls": ["https://ae01.alicdn.com/kf/small.webp"],
        }
        urls = promo_ar.collect_image_urls(raw)
        self.assertEqual(urls[0], raw["image_url"])
        self.assertIn(raw["product_main_image_url"], urls)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out.jpg"
            path = promo_ar.save_telegram_jpeg(urls, dest, opener=opener)
            self.assertEqual(path, str(dest))
            self.assertTrue(dest.read_bytes().startswith(b"\xff\xd8"))
            self.assertEqual(calls[0], raw["image_url"])
            self.assertEqual(calls[1], raw["product_main_image_url"])
            webp = BytesIO()
            from PIL import Image
            Image.new("RGB", (8, 8), (1, 2, 3)).save(webp, format="WEBP")
            self.assertTrue(promo_ar.bytes_to_jpeg(webp.getvalue(), Path(tmp) / "w.jpg"))

    def test_hourly_refuses_a_text_only_aliexpress_post(self):
        item = {"text": "<b>x</b>", "product_id": "1", "image_url": "", "image_urls": []}
        self.assertIsNone(hourly.prepare_aliexpress_photo(item))
        sent = hourly.publish("aliexpress", {"text": "<b>x</b>" * 400, "product_id": "1"})
        self.assertFalse(sent["ok"])
        self.assertIn("image", sent["error"])


class CouponPriorityTests(unittest.TestCase):
    def test_keyword_tiers_and_page_link_and_cooldown(self):
        tiers = coupons.load_priority_tiers()
        self.assertEqual(tiers[1], ["namshi"])
        self.assertEqual(tiers[2][:3], ["noon", "foot-locker", "crocs"])
        self.assertIn("shein", tiers[3])
        self.assertEqual(coupons.priority_tier("namshi"), 1)
        self.assertEqual(coupons.priority_tier("noon"), 2)
        self.assertEqual(coupons.priority_tier("under-armour"), 3)
        self.assertEqual(coupons.priority_tier("jeeny"), 99)
        md = "Priority 1: extra-store\n## Priority 2\n- noon\n"
        parsed = coupons.parse_keywords_md(md)
        self.assertEqual(parsed[1], ["extra-store"])
        self.assertIn("noon", parsed[2])
        rows = [
            {"store_key": "noon", "code": "N", "desc": "10% off", "terms": ""},
            {"store_key": "namshi", "code": "M", "desc": "5% off", "terms": ""},
            {"store_key": "jeeny", "code": "J", "desc": "20% off", "terms": ""},
        ]
        picked = coupons.pick_coupon(rows, set(), {"noon": {"coupon_intent_7d": 5000}}, allow_relax=False)
        self.assertEqual(picked["store_key"], "namshi")
        blocked = coupons.pick_coupon(
            rows, {"namshi"}, {"jeeny": {"coupon_intent_7d": 9000}}, allow_relax=False,
        )
        self.assertEqual(blocked["store_key"], "noon")
        text, _tid = coupons.build_telegram_coupon(
            {"store_key": "namshi", "store_name": "نمشي", "code": "NM", "desc": "Get 10% off", "terms": "New users only"},
            None,
        )
        self.assertIn(PAGE, text)
        self.assertIn("خصم 10%", text)
        self.assertNotIn("Get 10%", text)
        import schedule as sched
        cfg = sched.load_config()
        self.assertEqual(cfg["coupon_cooldown_minutes"], 60)
        self.assertEqual(hourly.coupon_cooldown_minutes({}), 60)


if __name__ == "__main__":
    unittest.main()


class SaleMentionCutTest(unittest.TestCase):
    def test_never_cuts_mid_word(self):
        full = {"title": "بدأت عروض بطاقات ميم على أمازون خصم 20٪ حتى 150 ريال — الكود Meem20 — حتى 14 ديسمبر"}
        self.assertIn("14 ديسمبر", promo_ar.campaign_label(full))
        self.assertNotIn("…", promo_ar.campaign_label(full))
        row = {"title": "🔥 بدأت عروض بطاقات ميم على أمازون خصم 20٪ حتى 150 ريال الكود Meem20 حتى 14 ديسمبر والمزيد من العروض " * 3}
        label = promo_ar.campaign_label(row)
        self.assertLessEqual(len(label), 201)
        self.assertTrue(label.endswith("…"))
        self.assertTrue(row["title"].startswith(label[:-1]) or promo_ar.replace_currency(row["title"]).startswith(label[:-1]))
        nxt = promo_ar.replace_currency(row["title"])[len(label) - 1:]
        self.assertTrue(nxt.startswith(" ") or nxt == "", nxt[:10])

