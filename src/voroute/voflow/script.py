"""Hinglish confirmation script. Isolated so LAI's Hinglish logic can port in here later."""

from voroute.models import Order

# ElevenLabs can still stumble on "haan" / "nahin". If a live call mispronounces
# either word, tweak the spelling here rather than changing the classifier.
_QUESTION = (
    "Agar order chahiye toh 'haan' kahiye. Agar nahin chahiye toh 'nahin' kahiye."
)


def format_amount(amount: float) -> str:
    """Digits only. The greeting already says rupaye, so the rupee sign is omitted."""

    if float(amount).is_integer():
        return str(int(amount))
    return f"{amount:.2f}"


def build_script(order: Order, brand_name: str = "") -> str:
    amount = format_amount(order.amount)
    brand = brand_name.strip()
    if brand:
        opening = (
            f"Namaste {order.customer_name} ji. Main {brand} ki taraf se baat kar raha hoon. "
            f"Aapne {amount} rupaye ka ek order kiya tha, cash on delivery. "
            "Main bas confirm karna chahta hoon ki aapko yeh order chahiye."
        )
    else:
        opening = (
            f"Namaste {order.customer_name} ji. Main aapke order ke liye baat kar raha hoon. "
            f"Aapne {amount} rupaye ka ek order kiya tha, cash on delivery. "
            "Main bas confirm karna chahta hoon ki aapko yeh order chahiye."
        )
    return f"{opening} {_QUESTION}"


def build_closing(name: str, status: str) -> str:
    """Spoken after the outcome is already recorded. UNCLEAR does not say which way it went."""

    if status == "CONFIRMED":
        return (
            f"Dhanyavaad {name} ji. Aapka order confirm ho gaya hai. "
            "Jald hi aapko mil jayega."
        )
    if status == "DECLINED":
        return (
            f"Theek hai {name} ji. Aapka order cancel kar diya gaya hai. Dhanyavaad."
        )
    if status == "UNCLEAR":
        return "Koi baat nahin. Humari team aapse jald hi sampark karegi. Dhanyavaad."
    raise ValueError(f"no closing line for {status}")
