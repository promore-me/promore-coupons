#!/usr/bin/env python3
"""AliExpress pool selection: Saudi SAR rows, rating, orders, and no repeats.

Run: python3 aliexpress/test_product_post.py
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_product_post as ali  # noqa: E402


def row(**kwargs):
    base = {
        "product_id": "1005001",
        "title": "سماعة لاسلكية",
        "price": 49.0,
        "original_price": 99.0,
        "currency": "SAR",
        "rating": 4.8,
        "orders": 15000,
        "image_url": "https://ae01.alicdn.com/kf/example.jpg",
        "url": "https://s.click.aliexpress.com/e/example",
        "ship_to": "SA",
    }
    base.update(kwargs)
    return base


class SelectTests(unittest.TestCase):
    def test_picks_the_highest_demand_qualified_product(self):
        products = [
            row(product_id="low", orders=800, rating=4.9),
            row(product_id="mid", orders=5000, rating=4.6),
            row(product_id="top", orders=20000, rating=4.7),
        ]
        chosen = ali.select_product(products, set())
        self.assertEqual(chosen["product_id"], "top")

    def test_filters_rating_orders_country_and_repeats(self):
        products = [
            row(product_id="stars", rating=4.4, orders=9000),
            row(product_id="quiet", orders=499, rating=4.9),
            row(product_id="us", ship_to="US"),
            row(product_id="usd", currency="USD", price=10),
            row(product_id="seen", orders=30000),
            row(product_id="ok", orders=2000, rating=4.5),
            row(product_id="percent-low", rating=80, orders=8000),
            row(product_id="percent-ok", rating=96, orders=3000),
            row(product_id="other-link", url="https://example.com/deal"),
        ]
        chosen = ali.select_product(products, {"seen"})
        self.assertEqual(chosen["product_id"], "percent-ok")
        self.assertEqual(ali.select_product([row(product_id="edge", rating=4.5, orders=500)], set())["product_id"], "edge")
        self.assertIsNone(ali.select_product([row(product_id="edge", rating=4.49, orders=500)], set()))
        self.assertIsNone(ali.select_product([row(product_id="edge", rating=4.5, orders=499)], set()))
        posted = ali.build_text(chosen)
        self.assertIn("\u20c1", posted)
        self.assertNotIn("ر.س", posted)
        self.assertNotIn("ريال", posted)
        self.assertLessEqual(len(posted), 1024)
        self.assertIn("https://s.click.aliexpress.com/e/example", ali.build_text(chosen))
        self.assertIn("سماعة لاسلكية", ali.build_text(chosen))

    def test_long_affiliate_href_is_a_closed_attribute(self):
        """Telegram rejects <a href="url> (no closing quote) as an empty attribute name.

        Pool rows use s.click.aliexpress.com/s/<long token>. The slash must stay
        inside the quoted href, or every product post fails and the slot is lost.
        """
        url = "https://s.click.aliexpress.com/s/" + ("Ab3Org" * 40) + "/extra"
        quoted = 'https://s.click.aliexpress.com/s/a"b&c'
        text = ali.build_text(row(url=url, product_id="1005010758608738", orders=21779))
        hrefs = re.findall(r'<a href="([^"]*)">', text)
        self.assertEqual(len(hrefs), 2, text)
        self.assertEqual(hrefs[0], url)
        self.assertTrue(hrefs[1].startswith("https://www.promore.me/"))
        escaped = ali.build_text(row(url=quoted))
        self.assertIn('href="https://s.click.aliexpress.com/s/a&quot;b&amp;c"', escaped)

    def test_missing_pool_and_exhausted_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "aliexpress_posted.json"
            missing = ali.draft(state, Path(tmp) / "pool_cache.json")
            self.assertEqual(missing["error"], "not configured")
            pool = Path(tmp) / "pool_cache.json"
            pool.write_text(json.dumps({"products": [row(product_id="only")]}), encoding="utf-8")
            ali.mark(state, "only")
            exhausted = ali.draft(state, pool)
            self.assertEqual(exhausted["error"], "nothing fresh")
            pool.write_text(json.dumps({"products": [row(product_id="fresh", orders=1200)]}), encoding="utf-8")
            drafted = ali.draft(state, pool)
            self.assertEqual(drafted["product_id"], "fresh")
            self.assertEqual(drafted["currency"], "SAR")
            self.assertNotIn("error", drafted)


if __name__ == "__main__":
    unittest.main()
