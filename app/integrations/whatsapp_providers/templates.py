"""The text of the template messages the platform sends (the providers that cannot send a named template turn it into this text)."""

from typing import Any

_GROUP = {"fr": "fr", "tun_lat": "fr", "unknown": "fr", "en": "en", "ar": "ar", "tun_ar": "ar"}  # Tunisian Latin is answered in French

_TEXT = {
    "booking_confirmed": {
        "fr": "Votre demande{ref} est confirmée. Notre équipe vous contactera très prochainement.",
        "en": "Your request{ref} is confirmed. Our team will contact you very soon.",
        "ar": "تم تأكيد طلبك{ref}. سيتصل بك فريقنا قريباً.",
    },
    "booking_rejected": {
        "fr": "Nous sommes désolés : votre demande{ref} n'a pas pu être acceptée. Contactez-nous pour d'autres options.",
        "en": "We are sorry: your request{ref} could not be accepted. Contact us for other options.",
        "ar": "نأسف: تعذّر قبول طلبك{ref}. تواصل معنا لخيارات أخرى.",
    },
    "reminder": {
        "fr": "Rappel : notre équipe reste à votre disposition pour votre demande{ref}.",
        "en": "Reminder: our team is at your disposal for your request{ref}.",
        "ar": "تذكير: فريقنا في خدمتك بخصوص طلبك{ref}.",
    },
}


def render_template(name: str, variables: dict[str, Any] | None = None) -> str:
    """The message for template `name`. `variables` may carry `reference` and `language`. An unknown template is written out plainly
    (name and variables) rather than dropped: a message is never silently lost."""
    variables = variables or {}
    group = _GROUP.get(str(variables.get("language") or "fr"), "fr")
    reference = variables.get("reference")
    known = _TEXT.get(name)
    if known is not None:
        return known[group].format(ref=f" ({reference})" if reference else "")
    details = ", ".join(f"{k}={v}" for k, v in variables.items() if k != "language")
    return f"{name}: {details}" if details else name
