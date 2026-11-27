"""The words of the healthcare pack, in French, English and Arabic. Fixed texts: nothing medical is ever composed by a language model.

`with_disclaimer` is the one place the medical disclaimer is added, and every triage text goes through it: there is no code path that
returns a triage message without it."""

from typing import Any

EMERGENCY_NUMBERS = {"samu": "190", "police": "197", "pompiers": "198", "garde_nationale": "193"}  # Tunisia

DISCLAIMER = {
    "fr": "Ceci n'est pas un avis médical. Consultez un professionnel de santé.",
    "en": "This is not medical advice. Please consult a healthcare professional.",
    "ar": "هذا ليس استشارة طبية. يرجى استشارة أخصائي صحي.",
}
_GROUP = {"fr": "fr", "tun_lat": "fr", "unknown": "fr", "en": "en", "ar": "ar", "tun_ar": "ar"}  # Tunisian Latin is answered in French

_TRIAGE = {
    "emergency": {
        "fr": "⚠️ Ce que vous décrivez peut être une urgence. Appelez immédiatement le 190 (SAMU) ou rendez-vous aux urgences les plus proches, "
              "et voyez un médecin sans attendre. Ne conduisez pas vous-même.",
        "en": "⚠️ What you describe may be an emergency. Call 190 (SAMU) immediately or go to the nearest emergency room, and see a doctor "
              "without delay. Do not drive yourself.",
        "ar": "⚠️ ما تصفه قد يكون حالة طارئة. اتصل فوراً بالرقم 190 (الإسعاف) أو توجه إلى أقرب قسم للطوارئ وراجع طبيباً دون تأخير. لا تقد السيارة بنفسك.",
    },
    "urgent": {
        "fr": "Ces symptômes demandent un avis médical rapide : consultez un médecin aujourd'hui ou dans les plus brefs délais. "
              "Si cela s'aggrave, appelez le 190 (SAMU).",
        "en": "These symptoms need prompt medical attention: see a doctor today or as soon as possible. If it gets worse, call 190 (SAMU).",
        "ar": "هذه الأعراض تتطلب رأياً طبياً سريعاً: راجع طبيباً اليوم أو في أقرب وقت. إذا ازداد الأمر سوءاً اتصل بالرقم 190 (الإسعاف).",
    },
    "routine": {
        "fr": "Je vous conseille d'en parler à un médecin lors d'une consultation : je peux enregistrer une demande de rendez-vous. "
              "Si cela s'aggrave, appelez le 190 (SAMU).",
        "en": "I advise you to talk to a doctor at a consultation: I can record an appointment request. If it gets worse, call 190 (SAMU).",
        "ar": "أنصحك بالتحدث إلى طبيب في استشارة: يمكنني تسجيل طلب موعد. إذا ازداد الأمر سوءاً اتصل بالرقم 190 (الإسعاف).",
    },
}
_EMERGENCY_NUMBERS_TEXT = {
    "fr": "En cas d'urgence vitale, appelez le 190 (SAMU) immédiatement. SAMU : 190 · Police : 197 · Pompiers : 198 · Garde nationale : 193.",
    "en": "In a life-threatening emergency, call 190 (SAMU) immediately. SAMU: 190 · Police: 197 · Fire brigade: 198 · National Guard: 193.",
    "ar": "في حالة خطر على الحياة اتصل فوراً بالرقم 190 (الإسعاف). الإسعاف: 190 · الشرطة: 197 · الحماية المدنية: 198 · الحرس الوطني: 193.",
}
_APPOINTMENT = {
    "fr": "Votre demande de rendez-vous a été enregistrée. Notre équipe vous contactera pour confirmer un créneau.",
    "en": "Your appointment request has been recorded. Our team will contact you to confirm a time slot.",
    "ar": "تم تسجيل طلب موعدك. سيتصل بك فريقنا لتأكيد الموعد.",
}
_CLINIC = {
    "fr": {"title": "Informations de la clinique", "address": "Adresse", "phone": "Téléphone", "hours": "Horaires", "specialties": "Spécialités", "unset": "non renseigné"},
    "en": {"title": "Clinic information", "address": "Address", "phone": "Phone", "hours": "Opening hours", "specialties": "Specialties", "unset": "not provided"},
    "ar": {"title": "معلومات العيادة", "address": "العنوان", "phone": "الهاتف", "hours": "ساعات العمل", "specialties": "التخصصات", "unset": "غير متوفر"},
}
NOT_CONFIGURED = "Non configuré"


def group(language: str | None) -> str:
    return _GROUP.get(language or "fr", "fr")


def with_disclaimer(text: str, language: str | None = "fr") -> str:
    """`text` followed by the disclaimer, in the customer's language. The only way a triage text is finished."""
    return f"{text.rstrip()} {DISCLAIMER[group(language)]}"


def triage_message(urgency: str, language: str | None = "fr") -> str:
    return with_disclaimer(_TRIAGE[urgency][group(language)], language)


def emergency_numbers_message(language: str | None = "fr") -> str:
    return _EMERGENCY_NUMBERS_TEXT[group(language)]


def appointment_message(language: str | None = "fr") -> str:
    return _APPOINTMENT[group(language)]


def clinic_message(info: dict[str, Any], language: str | None = "fr") -> str:
    labels = _CLINIC[group(language)]
    lines = [f"{labels['title']} : {info.get('name') or ''}".rstrip(" :")]
    for key in ("address", "phone", "hours"):
        value = info.get(key)
        lines.append(f"{labels[key]} : {labels['unset'] if not value or value == NOT_CONFIGURED else value}")
    if info.get("specialties"):
        lines.append(f"{labels['specialties']} : {', '.join(info['specialties'])}")
    return "\n".join(lines) + "\n" + emergency_numbers_message(language)
