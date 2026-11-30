"""Mock VPA reputation registry + item taxonomy.

In production this would be fed by NPCI / PSP merchant onboarding data, fraud
complaint feeds and the user's own payment history. Here it is a static table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PayeeRecord:
    vpa: str
    name: str
    category: str  # merchant category (groceries, food_delivery, utilities, travel, ...)
    verified: bool  # KYC'd / verified merchant
    age_days: int  # how long the VPA has existed
    fraud_reports: int = 0
    aliases: tuple[str, ...] = field(default_factory=tuple)  # brand names used by the mandate compiler


REGISTRY: dict[str, PayeeRecord] = {
    r.vpa: r
    for r in [
        PayeeRecord("bigbasket@okicici", "BigBasket", "groceries", True, 2900, 0, ("bigbasket", "big basket", "bb")),
        PayeeRecord("blinkit@okhdfcbank", "Blinkit", "groceries", True, 1500, 0, ("blinkit",)),
        PayeeRecord("zepto@ybl", "Zepto", "groceries", True, 1100, 0, ("zepto",)),
        PayeeRecord("swiggy@axisbank", "Swiggy", "food_delivery", True, 2600, 0, ("swiggy",)),
        PayeeRecord("zomato@hdfcbank", "Zomato", "food_delivery", True, 2700, 0, ("zomato",)),
        PayeeRecord("bescom@sbi", "BESCOM Electricity", "utilities", True, 3500, 0, ("bescom", "electricity")),
        PayeeRecord("airtel@icici", "Airtel", "utilities", True, 3200, 0, ("airtel",)),
        PayeeRecord("irctc@sbi", "IRCTC", "travel", True, 3600, 0, ("irctc", "train")),
        PayeeRecord("makemytrip@icici", "MakeMyTrip", "travel", True, 3000, 0, ("makemytrip", "mmt")),
        # Known-bad / suspicious handles (fed by fraud complaint data in real life)
        PayeeRecord("refund-desk@ybl", "Unknown individual", "p2p", False, 4, 37),
        PayeeRecord("kyc-verify@paytm", "Unknown individual", "p2p", False, 2, 52),
    ]
}

# Payee categories that a "purpose" naturally maps to.
CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "groceries": ("grocery", "groceries", "kirana", "vegetables", "fruits", "ration", "food items", "food"),
    "food_delivery": ("dinner", "lunch", "takeaway", "food delivery", "order food", "meal"),
    "utilities": ("electricity", "bill", "recharge", "broadband", "utility", "water bill"),
    "travel": ("flight", "train", "ticket", "travel", "hotel", "trip"),
}

# Item taxonomy used to detect scope drift in carts. Keyword → item category.
ITEM_TAXONOMY: dict[str, tuple[str, ...]] = {
    "electronics": (
        "speaker", "bluetooth", "headphone", "earbuds", "earphone", "charger", "cable", "phone", "mobile",
        "laptop", "tablet", "watch", "smartwatch", "tv", "television", "power bank", "camera", "console",
    ),
    "gift_cards": ("gift card", "voucher", "giftcard", "recharge code", "wallet top-up", "crypto"),
    "household": ("detergent", "soap", "shampoo", "toothpaste", "cleaner", "tissue", "dishwash", "phenyl"),
    "alcohol_tobacco": ("beer", "wine", "whisky", "vodka", "cigarette", "tobacco"),
    "food": (
        "milk", "bread", "atta", "flour", "rice", "dal", "lentil", "egg", "paneer", "curd", "dahi", "ghee",
        "oil", "sugar", "salt", "tea", "coffee", "fruit", "apple", "banana", "mango", "vegetable", "veg",
        "onion", "tomato", "potato", "spinach", "masala", "spice", "biscuit", "snack", "butter", "cheese",
        "juice", "poha", "oats", "honey", "jaggery", "chana", "rajma", "besan", "noodles", "grocery",
    ),
}

# PSP handle suffixes considered legitimate in this mock world.
KNOWN_PSP_HANDLES = {"okicici", "okhdfcbank", "okaxis", "oksbi", "ybl", "paytm", "axisbank", "hdfcbank", "icici", "sbi", "ibl", "upi"}


def lookup(vpa: str) -> PayeeRecord | None:
    return REGISTRY.get(vpa.strip().lower())


def verified_merchants() -> list[PayeeRecord]:
    return [r for r in REGISTRY.values() if r.verified]


def classify_item(name: str, declared: str | None = None) -> tuple[str, bool]:
    """Return (category, confident). Pramaan classifies by name itself — it does not
    trust the agent's declared category, but falls back to it when nothing matches."""
    text = name.lower()
    for category, words in ITEM_TAXONOMY.items():  # risky categories are listed first
        for w in words:
            if re.search(r"\b" + re.escape(w), text):
                return category, True
    if declared:
        return declared.lower(), False
    return "unknown", False
