"""Offline test: product-level dedup across color/size variants (owner, 2026-12-08)."""
import datetime, json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_post as m

CHAIR_BLACK = {"asin": "B0G6ZRMMZT", "title": "كرسي مكتب كبير وطويل من القماش للمكتب المنزلي من ايفوماو، اسود داكن",
               "discount_percent": 33, "discount_source": "amazon_badge", "reviews": 100}
CHAIR_BLUE = {"asin": "B0G6ZSSFYY", "title": "كرسي مكتب كبير وطويل من القماش للمكتب المنزلي من ايفوماو، ازرق/رمادي",
              "discount_percent": 33, "discount_source": "amazon_badge", "reviews": 100}
EARBUDS = {"asin": "B0F94D64P3", "title": "يوجرين سماعات اذن لاسلكية مفتوحة الاذن من كليب بادز (اسود)",
           "discount_percent": 23, "discount_source": "amazon_badge", "reviews": 100}


def ago(days=0, hours=0):
    return (m.now_utc() - datetime.timedelta(days=days, hours=hours)).isoformat(timespec="seconds")


def main():
    fails = []

    def check(cond, msg):
        print(("PASS " if cond else "FAIL ") + msg)
        if not cond:
            fails.append(msg)

    tmp = tempfile.mkdtemp()
    x_state = os.path.join(tmp, "posted.json")
    tg_state = os.path.join(tmp, "amazon_posted.json")
    m.DEFAULT_STATE, m.TELEGRAM_STATE = x_state, tg_state

    # X posted the black chair 1 day ago (old-style row: only stored short name, no product_key).
    json.dump({"posted": [{"asin": CHAIR_BLACK["asin"], "ts": ago(days=1),
                           "name": "كرسي مكتب كبير وطويل من القماش للمكتب المنزلي من ايفوماو"}]},
              open(x_state, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"posted": []}, open(tg_state, "w", encoding="utf-8"))
    pool = {"deals": [CHAIR_BLUE, EARBUDS]}
    m.fetch_deals.load_pool = lambda tag=None: pool

    d = m.draft(x_state)
    check(d.get("asin") == EARBUDS["asin"], f"X: blue variant of posted black chair skipped, other product picked ({d.get('asin') or d})")

    d = m.draft(tg_state)
    check(d.get("asin") == EARBUDS["asin"], f"Telegram: blue variant skipped via X's 7-day rows ({d.get('asin') or d})")

    # Telegram posted the black chair 10h ago; X has nothing.
    json.dump({"posted": []}, open(x_state, "w", encoding="utf-8"))
    json.dump({"posted": [{"asin": CHAIR_BLACK["asin"], "ts": ago(hours=10),
                           "name": "كرسي مكتب كبير وطويل من ايفوماو"}]},
              open(tg_state, "w", encoding="utf-8"), ensure_ascii=False)
    d = m.draft(tg_state)
    check(d.get("asin") == EARBUDS["asin"], f"Telegram: blue variant skipped via own rows ({d.get('asin') or d})")

    # Pool has only the blue variant -> no qualifying deal.
    pool["deals"] = [CHAIR_BLUE]
    d = m.draft(x_state)
    check("error" in d, f"X: only a color variant left -> no deal ({d})")
    pool["deals"] = [CHAIR_BLUE, EARBUDS]

    # Outside the window (8 days) the variant is allowed again.
    json.dump({"posted": [{"asin": CHAIR_BLACK["asin"], "ts": ago(days=8),
                           "name": "كرسي مكتب كبير وطويل من ايفوماو"}]},
              open(x_state, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"posted": []}, open(tg_state, "w", encoding="utf-8"))
    r = m.rank_candidates(x_state)
    asins = {i["asin"] for i in r["items"]}
    check(CHAIR_BLUE["asin"] in asins, f"X: variant posted 8 days ago no longer blocks ({sorted(asins)})")

    # Different models must not be merged.
    k = m.product_key_tokens
    check(not m.product_keys_match(k("جوال سامسونج جالكسي S25 الترا"), k("جوال سامسونج جالكسي S26 الترا")),
          "S25 Ultra vs S26 Ultra are different products")
    check(m.product_keys_match(k(CHAIR_BLACK["title"]), k(CHAIR_BLUE["title"])),
          "black vs blue chair titles are the same product")

    # mark() stores title + product_key.
    json.dump({"posted": [], "last_draft": {"asin": CHAIR_BLUE["asin"], "name": m.product_name(CHAIR_BLUE),
                                            "title": CHAIR_BLUE["title"]}},
              open(x_state, "w", encoding="utf-8"), ensure_ascii=False)
    m.mark(x_state, CHAIR_BLUE["asin"])
    row = json.load(open(x_state, encoding="utf-8"))["posted"][-1]
    check(bool(row.get("product_key")) and row.get("title") == CHAIR_BLUE["title"], f"mark stores title/product_key ({row})")

    print("n_fail", len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
