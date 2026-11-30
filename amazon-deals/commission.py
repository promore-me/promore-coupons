#!/usr/bin/env python3
"""Amazon.sa Associates commission rates and deal-category mapping.

Official source (Table 1, Standard Commission Schedule), fetched 2026-11-30:
https://affiliate-program.amazon.sa/help/node/topic/RXPHT8U84RAYDXZ/

Rates are used only to rank deals (estimated commission = sale price × rate).
They are never shown in post text. Unmapped items use the official
"All Other Categories" rate of 8%. No rates are invented.

Coach Products are 0% and should not be posted. Gift cards are 2%.
Bounties (Prime free trial / paid membership SAR 30, new-customer bonus
SAR 30) are not product-deal rates and are not used in ranking.
"""
from __future__ import annotations

import re

FEE_SCHEDULE_URL = (
    "https://affiliate-program.amazon.sa/help/node/topic/RXPHT8U84RAYDXZ/"
)

# Official Table 1 labels, in published order.
FEE_TABLE = [
    ("amazon_haul", "Amazon Haul", 0.15),
    ("luggage_apparel_shoes", "Luggage, Apparel, Shoes", 0.09),
    ("book_jewelry_watch", "Book / ebooks, Jewelry, Watch", 0.08),
    ("baby_beauty_health_sports_auto",
     "Baby, Beauty / Luxury beauty, Health & Personal Care, "
     "Personal Care Appliances, Music Instruments, Sports, Automotive", 0.07),
    ("furniture_music_office_tools",
     "Furniture, Music, Office Products, Tools", 0.05),
    ("home_grocery_outdoor_appliances_pets_toys",
     "Outdoor, Grocery, Home, Major Appliances, Pet Products, Toys", 0.04),
    ("electronics_pc_wireless_camera_video_games_giftcard",
     "Camera, PC Store, Wireless / Wireless Accessory, "
     "Electronics / Mobile Electronics, Video, Video Games, Gift Card", 0.02),
    ("coach", "Coach Products", 0.00),
    ("all_other", "All Other Categories", 0.08),
]

FEE_RATES = {key: rate for key, _label, rate in FEE_TABLE}
FEE_LABELS = {key: label for key, label, _rate in FEE_TABLE}

# Browse-node / gl_* symbols (already stripped of the gl_ prefix).
CATEGORY_TO_BUCKET = {
    "amazon_haul": "amazon_haul",
    "haul": "amazon_haul",
    "apparel": "luggage_apparel_shoes",
    "fashion": "luggage_apparel_shoes",
    "clothing": "luggage_apparel_shoes",
    "shoes": "luggage_apparel_shoes",
    "luggage": "luggage_apparel_shoes",
    "apparel_and_accessories": "luggage_apparel_shoes",
    "fashion_luggage": "luggage_apparel_shoes",
    "bag": "luggage_apparel_shoes",
    "bags": "luggage_apparel_shoes",
    "books": "book_jewelry_watch",
    "book": "book_jewelry_watch",
    "ebooks": "book_jewelry_watch",
    "ebook": "book_jewelry_watch",
    "digital_text": "book_jewelry_watch",
    "jewelry": "book_jewelry_watch",
    "jewellery": "book_jewelry_watch",
    "watches": "book_jewelry_watch",
    "watch": "book_jewelry_watch",
    "fashion_watches": "book_jewelry_watch",
    "baby": "baby_beauty_health_sports_auto",
    "baby_product": "baby_beauty_health_sports_auto",
    "baby_products": "baby_beauty_health_sports_auto",
    "beauty": "baby_beauty_health_sports_auto",
    "luxury_beauty": "baby_beauty_health_sports_auto",
    "drugstore": "baby_beauty_health_sports_auto",
    "health": "baby_beauty_health_sports_auto",
    "health_personal_care": "baby_beauty_health_sports_auto",
    "health_and_personal_care": "baby_beauty_health_sports_auto",
    "personal_care_appliances": "baby_beauty_health_sports_auto",
    "musical_instruments": "baby_beauty_health_sports_auto",
    "sports": "baby_beauty_health_sports_auto",
    "sport": "baby_beauty_health_sports_auto",
    "automotive": "baby_beauty_health_sports_auto",
    "auto": "baby_beauty_health_sports_auto",
    "furniture": "furniture_music_office_tools",
    "music": "furniture_music_office_tools",
    "office_product": "furniture_music_office_tools",
    "office_products": "furniture_music_office_tools",
    "office": "furniture_music_office_tools",
    "tools": "furniture_music_office_tools",
    "home": "home_grocery_outdoor_appliances_pets_toys",
    "kitchen": "home_grocery_outdoor_appliances_pets_toys",
    "grocery": "home_grocery_outdoor_appliances_pets_toys",
    "outdoors": "home_grocery_outdoor_appliances_pets_toys",
    "outdoor": "home_grocery_outdoor_appliances_pets_toys",
    "major_appliances": "home_grocery_outdoor_appliances_pets_toys",
    "appliances": "home_grocery_outdoor_appliances_pets_toys",
    "pet": "home_grocery_outdoor_appliances_pets_toys",
    "pet_products": "home_grocery_outdoor_appliances_pets_toys",
    "pet_supplies": "home_grocery_outdoor_appliances_pets_toys",
    "toys": "home_grocery_outdoor_appliances_pets_toys",
    "toys_and_games": "home_grocery_outdoor_appliances_pets_toys",
    "camera": "electronics_pc_wireless_camera_video_games_giftcard",
    "photo": "electronics_pc_wireless_camera_video_games_giftcard",
    "pc": "electronics_pc_wireless_camera_video_games_giftcard",
    "computers": "electronics_pc_wireless_camera_video_games_giftcard",
    "wireless": "electronics_pc_wireless_camera_video_games_giftcard",
    "electronics": "electronics_pc_wireless_camera_video_games_giftcard",
    "home_entertainment": "electronics_pc_wireless_camera_video_games_giftcard",
    "mobile": "electronics_pc_wireless_camera_video_games_giftcard",
    "video": "electronics_pc_wireless_camera_video_games_giftcard",
    "video_games": "electronics_pc_wireless_camera_video_games_giftcard",
    "videogames": "electronics_pc_wireless_camera_video_games_giftcard",
    "gift_card": "electronics_pc_wireless_camera_video_games_giftcard",
    "gift_cards": "electronics_pc_wireless_camera_video_games_giftcard",
    "digital_products_3": "electronics_pc_wireless_camera_video_games_giftcard",
    "coach": "coach",
}

# Product types that should override a broader browse category
# (e.g. a Kindle device filed under digital_text).
PRODUCT_TYPE_TO_BUCKET = {
    "SHOES": "luggage_apparel_shoes",
    "BOOT": "luggage_apparel_shoes",
    "SANDAL": "luggage_apparel_shoes",
    "APPAREL": "luggage_apparel_shoes",
    "SHIRT": "luggage_apparel_shoes",
    "DRESS": "luggage_apparel_shoes",
    "PANTS": "luggage_apparel_shoes",
    "SKIRT": "luggage_apparel_shoes",
    "JACKET": "luggage_apparel_shoes",
    "COAT": "luggage_apparel_shoes",
    "SWEATER": "luggage_apparel_shoes",
    "SOCKS": "luggage_apparel_shoes",
    "HAT": "luggage_apparel_shoes",
    "BELT": "luggage_apparel_shoes",
    "LUGGAGE": "luggage_apparel_shoes",
    "BACKPACK": "luggage_apparel_shoes",
    "HANDBAG": "luggage_apparel_shoes",
    "HANDBAGS": "luggage_apparel_shoes",
    "WALLET": "luggage_apparel_shoes",
    "SUITCASE": "luggage_apparel_shoes",
    "BOOK": "book_jewelry_watch",
    "EBOOK": "book_jewelry_watch",
    "WATCH": "book_jewelry_watch",
    "JEWELRY": "book_jewelry_watch",
    "NECKLACE": "book_jewelry_watch",
    "EARRING": "book_jewelry_watch",
    "RING": "book_jewelry_watch",
    "BRACELET": "book_jewelry_watch",
    "PERSONAL_CARE_APPLIANCE": "baby_beauty_health_sports_auto",
    "HAIR_DRYER": "baby_beauty_health_sports_auto",
    "ELECTRIC_SHAVER": "baby_beauty_health_sports_auto",
    "HAIR_TRIMMER": "baby_beauty_health_sports_auto",
    "MANUAL_SHAVING_RAZOR": "baby_beauty_health_sports_auto",
    "SKIN_MOISTURIZER": "baby_beauty_health_sports_auto",
    "SKIN_CLEANING_AGENT": "baby_beauty_health_sports_auto",
    "SKIN_CLEANING_WIPE": "baby_beauty_health_sports_auto",
    "SKIN_SERUM": "baby_beauty_health_sports_auto",
    "SKIN_CARE_AGENT": "baby_beauty_health_sports_auto",
    "HAIR_STYLING_AGENT": "baby_beauty_health_sports_auto",
    "SHAMPOO": "baby_beauty_health_sports_auto",
    "CONDITIONER": "baby_beauty_health_sports_auto",
    "MASCARA": "baby_beauty_health_sports_auto",
    "LIP_COLOR": "baby_beauty_health_sports_auto",
    "PERFUME": "baby_beauty_health_sports_auto",
    "PERSONAL_FRAGRANCE": "baby_beauty_health_sports_auto",
    "BODY_DEODORANT": "baby_beauty_health_sports_auto",
    "INCONTINENCE_PROTECTOR": "baby_beauty_health_sports_auto",
    "AUTO_OIL": "baby_beauty_health_sports_auto",
    "BIOMETRIC_MONITOR": "baby_beauty_health_sports_auto",
    "CHAIR": "furniture_music_office_tools",
    "SOFA": "furniture_music_office_tools",
    "TABLE": "furniture_music_office_tools",
    "DESK": "furniture_music_office_tools",
    "TELEVISION": "electronics_pc_wireless_camera_video_games_giftcard",
    "CELLULAR_PHONE": "electronics_pc_wireless_camera_video_games_giftcard",
    "HEADPHONES": "electronics_pc_wireless_camera_video_games_giftcard",
    "SPEAKERS": "electronics_pc_wireless_camera_video_games_giftcard",
    "MONITOR": "electronics_pc_wireless_camera_video_games_giftcard",
    "NOTEBOOK_COMPUTER": "electronics_pc_wireless_camera_video_games_giftcard",
    "PERSONAL_COMPUTER": "electronics_pc_wireless_camera_video_games_giftcard",
    "TABLET_COMPUTER": "electronics_pc_wireless_camera_video_games_giftcard",
    "VIDEO_GAME_CONSOLE": "electronics_pc_wireless_camera_video_games_giftcard",
    "VIDEO_GAME": "electronics_pc_wireless_camera_video_games_giftcard",
    "VIDEO_GAME_CONTROLLER": "electronics_pc_wireless_camera_video_games_giftcard",
    "CAMERA_DIGITAL": "electronics_pc_wireless_camera_video_games_giftcard",
    "KEYBOARDS": "electronics_pc_wireless_camera_video_games_giftcard",
    "COMPUTER_INPUT_DEVICE": "electronics_pc_wireless_camera_video_games_giftcard",
    "FLASH_MEMORY": "electronics_pc_wireless_camera_video_games_giftcard",
    "SOLID_STATE_DRIVE": "electronics_pc_wireless_camera_video_games_giftcard",
    "COMPUTER_DRIVE_OR_STORAGE": "electronics_pc_wireless_camera_video_games_giftcard",
    "INTERNAL_MEMORY": "electronics_pc_wireless_camera_video_games_giftcard",
    "COMPUTER_PROCESSOR": "electronics_pc_wireless_camera_video_games_giftcard",
    "POWER_BANK": "electronics_pc_wireless_camera_video_games_giftcard",
    "CHARGING_ADAPTER": "electronics_pc_wireless_camera_video_games_giftcard",
    "ELECTRONIC_CABLE": "electronics_pc_wireless_camera_video_games_giftcard",
    "ROUTER": "electronics_pc_wireless_camera_video_games_giftcard",
    "CONSUMER_ELECTRONICS": "electronics_pc_wireless_camera_video_games_giftcard",
    "DIGITAL_DEVICE_3": "electronics_pc_wireless_camera_video_games_giftcard",
    "AMAZON_BOOK_READER": "electronics_pc_wireless_camera_video_games_giftcard",
    "SMARTWATCH": "electronics_pc_wireless_camera_video_games_giftcard",
    "BATTERY": "electronics_pc_wireless_camera_video_games_giftcard",
    "PORTABLE_ELECTRONIC_DEVICE_STAND": "electronics_pc_wireless_camera_video_games_giftcard",
    "ROBOTIC_VACUUM_CLEANER": "home_grocery_outdoor_appliances_pets_toys",
    "VACUUM_CLEANER": "home_grocery_outdoor_appliances_pets_toys",
    "COFFEE_MAKER": "home_grocery_outdoor_appliances_pets_toys",
    "BLENDER": "home_grocery_outdoor_appliances_pets_toys",
    "FOOD_BLENDER": "home_grocery_outdoor_appliances_pets_toys",
    "AIR_FRYER": "home_grocery_outdoor_appliances_pets_toys",
    "MICROWAVE_OVEN": "home_grocery_outdoor_appliances_pets_toys",
    "REFRIGERATOR": "home_grocery_outdoor_appliances_pets_toys",
    "WASHER": "home_grocery_outdoor_appliances_pets_toys",
    "WASHER_DRYER_COMBINATION": "home_grocery_outdoor_appliances_pets_toys",
    "AIR_PURIFIER": "home_grocery_outdoor_appliances_pets_toys",
    "IRON": "home_grocery_outdoor_appliances_pets_toys",
    "TEXTILE_IRON": "home_grocery_outdoor_appliances_pets_toys",
    "ELECTRIC_WATER_BOILER": "home_grocery_outdoor_appliances_pets_toys",
    "ELECTRIC_FOOD_MILL_GRINDER": "home_grocery_outdoor_appliances_pets_toys",
    "MANUAL_FOOD_MILL_GRINDER": "home_grocery_outdoor_appliances_pets_toys",
    "PRESSURE_COOKER": "home_grocery_outdoor_appliances_pets_toys",
    "SAUTE_FRY_PAN": "home_grocery_outdoor_appliances_pets_toys",
    "COOKWARE_SET": "home_grocery_outdoor_appliances_pets_toys",
    "CUTTING_BOARD": "home_grocery_outdoor_appliances_pets_toys",
    "FOOD_STORAGE_CONTAINER": "home_grocery_outdoor_appliances_pets_toys",
    "BOTTLE": "home_grocery_outdoor_appliances_pets_toys",
    "WATER": "home_grocery_outdoor_appliances_pets_toys",
    "CEREAL": "home_grocery_outdoor_appliances_pets_toys",
    "GROCERY": "home_grocery_outdoor_appliances_pets_toys",
    "COFFEE": "home_grocery_outdoor_appliances_pets_toys",
    "TEA": "home_grocery_outdoor_appliances_pets_toys",
    "DAIRY_BASED_DRINK": "home_grocery_outdoor_appliances_pets_toys",
    "DAIRY_BASED_BUTTER": "home_grocery_outdoor_appliances_pets_toys",
    "EDIBLE_OIL_VEGETABLE": "home_grocery_outdoor_appliances_pets_toys",
    "CHOCOLATE_CANDY": "home_grocery_outdoor_appliances_pets_toys",
    "DRINK_FLAVORED": "home_grocery_outdoor_appliances_pets_toys",
    "SNACK_FOOD_BAR": "home_grocery_outdoor_appliances_pets_toys",
    "COOKIE": "home_grocery_outdoor_appliances_pets_toys",
    "TOY_FIGURE": "home_grocery_outdoor_appliances_pets_toys",
    "TOYS_AND_GAMES": "home_grocery_outdoor_appliances_pets_toys",
    "LAUNDRY_DETERGENT": "home_grocery_outdoor_appliances_pets_toys",
    "FABRIC_SOFTENER": "home_grocery_outdoor_appliances_pets_toys",
    "DISHWASHER_DETERGENT": "home_grocery_outdoor_appliances_pets_toys",
    "CLEANING_AGENT": "home_grocery_outdoor_appliances_pets_toys",
    "BLEACH": "home_grocery_outdoor_appliances_pets_toys",
    "WASTE_BAG": "home_grocery_outdoor_appliances_pets_toys",
    "FACIAL_TISSUE": "baby_beauty_health_sports_auto",
    "POTABLE_WATER_FILTER": "furniture_music_office_tools",
    "ITEM_CONTAINER": "furniture_music_office_tools",
    "3D_PRINTER": "all_other",
}

# Title fallback, lowest official rates first so a phone is never
# scored as "All Other" 8%. Phrases are matched as case-insensitive
# substrings on the NFC title.
_TITLE_RULES = [
    ("coach", (
        "كوتش", " coach ", "coach ",
    )),
    ("electronics_pc_wireless_camera_video_games_giftcard", (
        "بطاقة هدية", "gift card", "giftcard",
        "ساعة ذكية", "ساعه ذكية", "smartwatch", "smart watch",
        "apple watch", "هواوي ساعة", "هواوي ساعه",
        "جوال", "هاتف", "ايفون", "آيفون", "iphone", "smartphone",
        "galaxy", "جالكسي",
        "لابتوب", "لاب توب", "كمبيوتر", "حاسوب", "laptop", "notebook",
        "تابلت", "ايباد", "آيباد", "tablet", "ipad",
        "تلفزيون", "تلفاز", "television", " tv ",
        "شاشة ألعاب", "شاشة العاب", "شاشة كمبيوتر", "monitor",
        "سماعات", "سماعة", "هيدفون", "headphones", "earbuds",
        "كاميرا", "camera",
        "راوتر", "راوتر", "router",
        "باور بانك", "power bank", "شاحن",
        "ssd", "nvme", "هارد ديسك", "hard disk", "ذاكرة",
        "معالج", "لوحة ام", "لوحة أم", "motherboard", "rtx", "nvidia",
        "بلايستيشن", "بلاي ستيشن", "playstation", "xbox", "نينتندو",
        "nintendo", "video game",
        "كيندل", "kindle", "fire tv", "echo ",
        "ساوند بار", "soundbar", "sound bar",
        "بطارية", "بطاريه", "بطاريات", "battery", "batteries",
    )),
    ("amazon_haul", (
        "amazon haul", "أمازون هول", "امازون هول",
    )),
    ("luggage_apparel_shoes", (
        "شنطة", "شنطه", "حقيبة", "حقيبه", "حقيبة يد", "توت ",
        "حذاء", "حذا", "جزمة", "جزمه", "شبشب", "صندل",
        "فستان", "قميص", "بنطلون", "بنطال", "جاكيت", "معطف",
        "عباية", "عبايه", "ملابس", "حزام", "محفظة", "محافظ",
        "shoes", "sneaker", "jacket", "dress", "hoodie",
        "backpack", "luggage", "handbag", "tote",
    )),
    ("book_jewelry_watch", (
        "مجوهرات", "ذهب", "فضة", "فضه", "خاتم", "أقراط", "اقرط",
        "سلسلة", "سلسله", "أسورة", "اسورة", "سوار", "عقد ",
        "jewelry", "earring", "necklace", "bracelet", "swarovski",
        "كتاب", "رواية", "روايه", "ebook",
        "ساعة", "ساعه", "watch",
    )),
    ("baby_beauty_health_sports_auto", (
        "حفاض", "حفاضات", "رضيع", "بيبي جوي", "baby joy",
        "عطر", "بارفان", "او دو", "أو دو", "perfume", "edp",
        "شامبو", "بلسم", "مرطب", "سيروم", "كريم ",
        "مكياج", "ماسكارا", "أحمر شفاه", "احمر شفاه",
        "مجفف شعر", "ماكينة حلاقة", "ماكينة حلاقه", "ليزر إزالة", "ليزر ازالة",
        "shampoo", "moisturizer", "serum", "mascara",
        "مضرب", "كرة ", "كورة", "رياضي", "تنس",
        "زيت محرك", "للسيارة", "للسياره",
        "مناديل وجه", "مناديل للوجه", "مناديل حمام", "مناديل", "فوط صحية", "فوط ",
        "moisturiser", "moisturizer", "shower gel", "غسول",
        "ديتول", "مطهر", "مضاد للبكتيريا",
        "زيت الفيف", "للشعر",
    )),
    ("furniture_music_office_tools", (
        "كرسي", "طاولة", "طاوله", "مكتب", "أريكة", "اريكة",
        "chair", "sofa", "desk",
        "مثقاب", "drill",
    )),
    ("home_grocery_outdoor_appliances_pets_toys", (
        "ساعة حائط", "wall clock",
        "ليغو", "lego", "لعبة", "لعبه", "دمية", "دميه",
        "مكنسة", "مكنسه", "قلاية", "قلايه", "مايكرويف",
        "ثلاجة", "ثلاجه", "غسالة", "غساله", "مكواة", "مكواه",
        "خلاط", "قدر ضغط", "مقلاة", "مقلاه", "أواني", "اواني",
        "منقي هواء", "غلاية", "غلايه", "ماكينة قهوة", "ماكينة قهوه",
        "أرز", "ارز", "حليب", "مياه", "شاي", "قهوة", "حبوب",
        "vacuum", "air fryer", "blender", "coffee maker",
        "refrigerator", "washer",
        "سائل غسيل", "سائل تنظيف", "منظف", "مسحوق غسيل",
        "أكياس قمامة", "اكياس قمامه", "قمامة",
        "شرائط تعليق", "شريط تثبيت",
        "قاتل بعوض",
        "ماكينة تحضير الخبز", "محضر الخبز",
        "شوك ", "أدوات مائدة", "ادوات مائدة", "ادوات مطبخ",
        "زجاجة", "زجاجه", "كوب حراري", "ستانلس ستيل", "stainless steel",
        "owala", "freesip",
        "رف تخزين", "وحدة أرفف", "وحده ارفف", "أرفف", "ارفف",
    )),
    ("all_other", (
        "طابعة ثلاثية", "طابعات ثلاثية", "3d printer", "ثلاثية الابعاد",
        "ثلاثية الأبعاد",
    )),
]

# Device types that must not stay on the digital_text / books 8% bucket.
_DEVICE_TYPES = {
    "AMAZON_BOOK_READER", "TABLET_COMPUTER", "DIGITAL_DEVICE_3",
    "SMARTWATCH", "CELLULAR_PHONE", "TELEVISION",
}


def _norm_cat(value):
    if not value:
        return ""
    s = str(value).strip().lower().replace("gl_", "")
    return s.replace("-", "_").replace(" ", "_")


def _norm_type(value):
    if not value:
        return ""
    return str(value).strip().upper().replace(" ", "_")


def _title_haystack(title):
    t = " " + (title or "").strip().lower() + " "
    return t


_APPAREL_HINTS = (
    "شنطة", "شنطه", "حقيبة", "حقيبه", "حذاء", "شبشب", "صندل",
    "فستان", "قميص", "بنطلون", "جاكيت", "عباية", "عبايه", "ملابس",
    "shoes", "sneaker", "jacket", "dress", "hoodie", "handbag", "tote",
    "backpack", "luggage",
)
_STRONG_ELECTRONICS = (
    "جوال", "هاتف", "ايفون", "آيفون", "iphone", "smartphone", "galaxy", "جالكسي",
    "لابتوب", "لاب توب", "كمبيوتر", "laptop", "notebook",
    "تلفزيون", "تلفاز", "television",
    "ssd", "nvme", "playstation", "xbox",
)


def _hay_has(hay, needles):
    return any(n.lower() in hay for n in needles)


def bucket_from_title(title):
    hay = _title_haystack(title)
    if not hay.strip():
        return None
    # Wall clocks contain "ساعة" but are Home, not Watch.
    if _hay_has(hay, ("ساعة حائط", "ساعه حائط", "wall clock")):
        return "home_grocery_outdoor_appliances_pets_toys"
    # A "camera-style bag" still has كاميرا in the title; prefer apparel
    # unless a clearly electronic product is named.
    if _hay_has(hay, _APPAREL_HINTS) and not _hay_has(hay, _STRONG_ELECTRONICS):
        if _hay_has(hay, ("كوتش", " coach ", "coach ")):
            return "coach"
        return "luggage_apparel_shoes"
    for bucket, needles in _TITLE_RULES:
        for needle in needles:
            if needle.lower() in hay:
                return bucket
    return None


def fee_bucket_for(deal):
    """Return (bucket, rate, source) for a deal dict.

    source is one of: category, product_type, title, default.
    """
    ptype = _norm_type(deal.get("product_type"))
    cat = _norm_cat(deal.get("category"))

    bucket = None
    source = None
    if cat and cat in CATEGORY_TO_BUCKET:
        bucket = CATEGORY_TO_BUCKET[cat]
        source = "category"
        if ptype in _DEVICE_TYPES and bucket == "book_jewelry_watch":
            bucket = "electronics_pc_wireless_camera_video_games_giftcard"
            source = "product_type"
        # A smartwatch filed under watches stays official Watch 8% only
        # when the browse category itself is watches; otherwise type wins.
        elif ptype == "SMARTWATCH" and cat not in {"watches", "watch", "fashion_watches"}:
            bucket = "electronics_pc_wireless_camera_video_games_giftcard"
            source = "product_type"
    if bucket is None and ptype and ptype in PRODUCT_TYPE_TO_BUCKET:
        bucket = PRODUCT_TYPE_TO_BUCKET[ptype]
        source = "product_type"
    if bucket is None:
        titled = bucket_from_title(deal.get("title"))
        if titled:
            bucket = titled
            source = "title"
    if bucket is None:
        bucket = "all_other"
        source = "default"
    return bucket, FEE_RATES[bucket], source


def ranking_price(deal):
    """Sale price for ranking only. Never used in post captions.

    Carousel cards sometimes parse as 1–4 SAR for expensive items.
    If a badge discount and list price imply a realistic sale price,
    use that implied figure instead of the broken parse.
    """
    def _num(v):
        try:
            if v is None or v == "":
                return None
            x = float(v)
            return x if x > 0 else None
        except (TypeError, ValueError):
            return None

    price = _num(deal.get("price"))
    was = _num(deal.get("was_price"))
    pct = deal.get("discount_percent")
    try:
        pct = float(pct) if pct is not None else None
    except (TypeError, ValueError):
        pct = None
    implied = None
    if was is not None and pct is not None and 0 < pct < 100:
        implied = was * (1.0 - pct / 100.0)
        if implied <= 0:
            implied = None
    if price is not None and price < 10 and implied is not None and implied >= 20:
        return implied
    if price is not None and price < 10 and was is not None and was >= 50 and implied is None:
        return None
    if price is not None:
        return price
    return implied


def estimated_commission(deal):
    """Return a dict with bucket, official rate, ranking price, and estimate."""
    bucket, rate, source = fee_bucket_for(deal)
    price = ranking_price(deal)
    est = round(price * rate, 4) if price is not None else 0.0
    return {
        "fee_bucket": bucket,
        "fee_label": FEE_LABELS[bucket],
        "fee_rate": rate,
        "fee_source": source,
        "ranking_price": price,
        "estimated_commission": est,
    }


def diversify(cands, *, key, limit, max_per_bucket):
    """Keep top-scoring deals while capping how many share a fee bucket."""
    picked, overflow, counts = [], [], {}
    for d in cands:
        bucket = key(d)
        if counts.get(bucket, 0) < max_per_bucket:
            picked.append(d)
            counts[bucket] = counts.get(bucket, 0) + 1
        else:
            overflow.append(d)
        if limit is not None and len(picked) >= limit:
            break
    if limit is not None and len(picked) < limit:
        need = limit - len(picked)
        picked.extend(overflow[:need])
    elif limit is None:
        picked.extend(overflow)
    return picked
