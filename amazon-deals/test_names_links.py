#!/usr/bin/env python3
"""Regression test for product names + Amazon link rules (owner rule 2026-12-01).
Run: python3 test_names_links.py   (exit 1 on failure)"""
import itertools, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_post as mp, amazon_links as L

fails = []
def check(cond, msg):
    if not cond:
        fails.append(msg)

# 1) problem titles (real ones that produced bad/unclear names)
PROBLEMS = [
    ("\u200eالتخفي - المقاس 12 - حدد مقاسك قبل الشراء - Oura Ring 5 | مقاس 12، مستشعرات ذكية", None, "Oura Ring 5"),
    ("التخفي - Oura Ring 5", None, "Oura Ring 5"),
    ("أسود - المقاس L - سامسونج ساعة جالكسي 8 الذكية، 44 مم", None, "سامسونج"),
    ("سماعات أذن ايربودز برو 3 اللاسلكية من ابل، خاصية إلغاء الضوضاء", "HEADPHONES", "ايربودز"),
    ("ماكينة حلاقة الكل في واحد سلسلة 7000 13 في 1 للرجال من فيليبس MG7922/15", None, "فيليبس"),
    ("شاشة ألعاب روج سويفت من اسوس مقاس 27 بوصة 4K QD-OLED (PG27UCDM) - 240Hz", None, "اسوس"),
    ("زجاجة مياه بحجم 40×330 مل من بيرين", "WATER", "بيرين"),
    # t150 / Telegram 1875: old name "جهاز تتبع متتبع ام جي قابل للارتداء للصحة واللياقة البدنية" had no brand
    ("متتبع ام جي قابل للارتداء للصحة واللياقة البدنية ومراقبة ضغط الدم وتتبع النشاط والنوم وتخطيط القلب "
     "وإشعارات ضربات القلب غير المنتظمة مع بطارية تدوم حتى 14 يوم وعضوية لمدة 12 شهر من ووب لايف | 24/7 Activity",
     "BIOMETRIC_MONITOR", "ووب"),
    ("سماعات اذن فري كليب 2 لاسلكية من هواوي، سماعات اذن بلوتوث، متوافقة مع ايفون 17", "HEADPHONES", "هواوي"),
    ("مجموعة ذاكرة PUSKILL DDR4 سعة 32GB (2×16GB) | مجموعة ذاكرة لأجهزة الكمبيوتر المكتبية من إنتل", None, "PUSKILL"),
    # t217: never drop "10 واط" and leave a dangling "بقدرة من <brand>"
    ("ماكينة نقش وقطع بالليزر M2 بقدرة 10 واط، كاميرتين مدمجتين، تصميم مغلق آمن من الفئة الأولى "
     "للأعمال اليدوية والمشروعات المنزلية، تدعم النقش بالليزر على الخشب والجلد واللباد والأقمشة والورق من xTool",
     None, "xTool"),
]
for title, pt, must in PROBLEMS:
    n = mp.product_name({"title": title, "product_type": pt})
    check(n and must in n, f"name for {title[:40]!r} -> {n!r} (must contain {must!r})")
    if n:
        check(not n.startswith(("التخفي", "أسود", "المقاس")), f"variant lead: {n!r}")
        check("سماعة سماعات" not in n, f"dup type: {n!r}")
# t217: number+unit stay with "بقدرة"; no mid-phrase cut
_XTOOL = ("ماكينة نقش وقطع بالليزر M2 بقدرة 10 واط، كاميرتين مدمجتين، تصميم مغلق آمن من الفئة الأولى "
          "للأعمال اليدوية والمشروعات المنزلية، تدعم النقش بالليزر على الخشب والجلد واللباد والأقمشة والورق من xTool")
_xname = mp.product_name({"title": _XTOOL})
check(_xname == "ماكينة نقش وقطع بالليزر M2 بقدرة 10 واط من xTool", f"xtool name {_xname!r}")
check("بقدرة من" not in (_xname or ""), f"dangling قدرة من: {_xname!r}")
check("10 واط" in (_xname or ""), f"wattage dropped: {_xname!r}")
# mid-phrase cuts must not leave "بقدرة" / "من", and must keep number+unit together
for raw, expect in [
    (["ماكينة", "نقش", "وقطع", "بالليزر", "M2", "بقدرة", "10", "واط"],
     ["ماكينة", "نقش", "وقطع", "بالليزر", "M2", "بقدرة", "10", "واط"]),
    (["ماكينة", "نقش", "وقطع", "بالليزر", "M2", "بقدرة", "10", "واط", "مغلقة"],
     ["ماكينة", "نقش", "وقطع", "بالليزر", "M2", "بقدرة", "10", "واط"]),
]:
    got = mp._snap_cut(raw, 8)
    check(got == expect, f"snap_cut {raw} -> {got} expected {expect}")
    check(got[-1:] != ["بقدرة"] and got[-1:] != ["من"] and got[-2:] != ["بقدرة", "10"],
          f"snap left a dangling measure: {got}")

for title in ["MSI PRO MP273Q E7 ضمان و دعم", "التخفي - المقاس 12", "Owala FreeSip - Stainless Steel - 32-oz.",
              "ماكينة حلاقة الكل في واحد سلسلة 7000 13 في 1 للرجال MG7922/15",   # no brand in title -> skip
              "مكتب كهربائي قائم بارتفاع قابل للتعديل 120 × 60 سم"]:
    check(mp.product_name({"title": title}) is None, f"should skip {title!r}")

# 2) current deals pool: every accepted name passes validation; every X draft fits 280
HERE = os.path.dirname(os.path.abspath(__file__))
pool, _seen = [], set()
for fn in ("pool_cache.json", "test_pool_20261130.json"):   # live pool + frozen 358-deal fixture
    try:
        for d in json.load(open(os.path.join(HERE, fn))).get("deals") or []:
            if d.get("asin") not in _seen:
                _seen.add(d.get("asin")); pool.append(d)
    except FileNotFoundError:
        pass
accepted = [(d, mp.product_name(d)) for d in pool]
accepted = [(d, n) for d, n in accepted if n]
for d, n in accepted:
    check(not mp.name_problems(n), f"{d['asin']} {n!r} {mp.name_problems(n)}")
    b = mp.product_brand(d["title"])
    check(bool(b) and mp._has_brand(n, b), f"brand missing: {d['asin']} {n!r} brand={b!r}")
    url = L.product_url(d["asin"])
    check(not L.link_problems(url), f"url {url}")
    for tpl, cta in itertools.product(mp.TEMPLATES, mp.TG_CTA_VARIANTS):
        t = mp.build_text(tpl, n, 70, url, extra_lines=[cta])
        check(mp.x_len(t) <= 280, f"x_len {mp.x_len(t)} {d['asin']}")
        check(n in t, f"name shortened in X text for {d['asin']}: {n!r}")
        L.assert_links_ok(t)
    tg = mp.build_telegram_text(n, 30, url, follow=True, price=d.get("price"), was_price=d.get("was_price"))
    L.assert_links_ok(tg)

# 3) link guard refuses bad links
for bad in ["https://www.amazon.sa/-/ar/dp/B0GRJTN7M9?tag=pmme06-21",
            "https://www.amazon.sa/dp/B0GRJTN7M9",
            "https://www.amazon.sa/dp/B0GRJTN7M9?tag=other-21",
            "https://amzn.to/abc"]:
    check(bool(L.text_problems("x " + bad)), f"guard accepted {bad}")
check(L.ar_tagged("https://www.amazon.sa/prime") == "https://www.amazon.sa/prime?tag=pmme06-21", "prime url")


# 4) Telegram category hashtags (channel-specific); X text stays unchanged
CASES = [
    ({"category": "wireless", "product_type": "CELLULAR_PHONE", "title": "سامسونج جوال جالكسي"}, "جوالات_وإكسسوارات"),
    ({"category": "pc", "product_type": "MONITOR", "title": "شاشة ألعاب"}, "إلكترونيات"),
    ({"category": "beauty", "product_type": "SKIN_MOISTURIZER", "title": "مرطب"}, "جمال_وعناية"),
    ({"category": "luxury_beauty", "product_type": "PERSONAL_FRAGRANCE", "title": "عطر"}, "عطور"),
    ({"category": "baby_product", "product_type": "SHAMPOO", "title": "جونسون شامبو للأطفال"}, "أطفال"),
    ({"category": "drugstore", "product_type": "LAUNDRY_DETERGENT", "title": "مسحوق غسيل اومو"}, "البيت"),
    ({"category": "kitchen", "product_type": "COFFEE_MAKER", "title": "ماكينة قهوة"}, "المطبخ"),
    ({"category": "grocery", "product_type": "EDIBLE_OIL_VEGETABLE", "title": "زيت زيتون"}, "بقالة"),
    ({"category": "sports", "product_type": "ROWING_MACHINE", "title": "جهاز تجديف"}, "رياضة"),
    ({"category": "major_appliances", "product_type": "WASHER", "title": "غسالة"}, "أجهزة_كهربائية"),
    ({"category": None, "product_type": None, "title": "جهاز مشي كهربائي لللياقة"}, "رياضة"),
    ({"category": "biss", "product_type": "3D_PRINTER", "title": "طابعة ثلاثية الأبعاد"}, None),
    ({"category": "drugstore", "product_type": None, "title": "منتج عام بدون كلمات مميزة"}, None),
]
for deal, expect in CASES:
    got = mp.category_tag_for(deal)
    check(got == expect, f"tag {deal} -> {got!r} expected {expect!r}")
# X drafts never get a channel-specific category hashtag
for d, n in accepted[:5]:
    url = L.product_url(d["asin"])
    t = mp.build_text(mp.TEMPLATES[0], n, 40, url, extra_lines=[mp.TG_CTA_VARIANTS[0]])
    check("@promoredotme" not in t, f"X text leaked channel tag for {d['asin']}")
    tg = mp.build_telegram_text(n, 30, url, price=d.get("price"), was_price=d.get("was_price"), deal=d)
    check("#أمازون" in tg and "#عروض_السعودية" in tg, f"telegram missing base tags {d['asin']}")
    tag = mp.category_tag_for(d)
    if tag:
        labeled = f"التصنيف: #{tag}\n"
        check(labeled in tg, f"telegram missing {labeled!r} for {d['asin']}")
        check(f"#أمازون #عروض_السعودية #{tag}" not in tg, f"category tag still on hashtag line for {d['asin']}")
        check(tg.index(labeled) < tg.index("#أمازون #عروض_السعودية"), f"التصنيف after hashtags for {d['asin']}")
    else:
        check("@promoredotme" not in tg and f"التصنيف: #{mp.amazon_fallback_tag()}" in tg,
              f"telegram missing fallback category line for {d['asin']}: {tg[-80:]}")
# no deal / unknown -> same hashtags as before
plain = mp.build_telegram_text("تجربة", 20, "https://www.amazon.sa/dp/B0GRJTN7M9?tag=pmme06-21")
check(plain.rstrip().endswith("#أمازون #عروض_السعودية"), f"plain telegram hashtags changed: {plain[-60:]!r}")
check("@promoredotme" not in plain and f"التصنيف: #{mp.amazon_fallback_tag()}" in plain, "plain telegram missing fallback category line")
check(not __import__("re").search(r"#\w+@", plain), "category hashtag glued to a mention")

print(json.dumps({"pool": len(pool), "accepted": len(accepted), "skipped": len(pool) - len(accepted),
                  "failures": fails[:30], "n_fail": len(fails)}, ensure_ascii=False, indent=1))
sys.exit(1 if fails else 0)
