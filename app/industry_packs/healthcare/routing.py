"""Reading a message for the healthcare pack: which of its tools it asks for, and how urgent a symptom is. Keywords only, in French, English,
Arabic and Tunisian Latin: no classifier, no language model (the travel intent classifier knows no medical intents, and a medical triage must
never depend on a model's guess).

Matching is on folded text (no accents, one apostrophe, lower case) with word boundaries for Latin words, so "avc" is not found in "avec"."""

import re
import unicodedata


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower().replace("’", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")


def _matcher(keywords: list[str]) -> "re.Pattern[str]":
    parts = []
    for word in keywords:
        escaped = re.escape(fold(word))
        parts.append(escaped if re.search(r"[؀-ۿ]", word) else rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
    return re.compile("|".join(parts))


# What may be an emergency. A superset of the brief's list (the same phrases, their usual variants, Arabic): when in doubt, escalate.
EMERGENCY_SYMPTOMS = _matcher([
    "douleur thoracique", "douleur dans la poitrine", "chest pain", "difficultés à respirer", "difficulté à respirer", "difficulté respiratoire",
    "du mal à respirer", "can't breathe", "cannot breathe", "trouble breathing", "difficulty breathing", "short of breath", "perte de connaissance",
    "évanoui", "inconscient", "unconscious", "fainted", "saignement abondant", "hémorragie", "heavy bleeding", "severe bleeding", "accident",
    "convulsion", "convulsions", "seizure", "avc", "stroke", "crise cardiaque", "heart attack", "overdose",
    "ألم في الصدر", "صعوبة في التنفس", "فقدان الوعي", "نزيف", "تشنج", "جلطة", "سكتة",
])
URGENT_SYMPTOMS = _matcher([
    "fièvre élevée", "forte fièvre", "high fever", "vomissements", "vomissement", "vomiting", "diarrhée sévère", "severe diarrhea",
    "douleur intense", "intense pain", "severe pain", "blessure", "injury", "حمى شديدة", "ألم شديد", "قيء",
])

_EMERGENCY_NUMBERS = _matcher(["urgence", "urgences", "emergency", "secours", "samu", "ambulance", "numéro d'urgence", "إسعاف", "طوارئ", "نجدة"])
_APPOINTMENT = _matcher([
    "rendez-vous", "rendez vous", "rdv", "consultation", "réserver", "prendre rendez", "appointment", "book a", "booking", "schedule",
    "موعد", "حجز", "mawed", "maw3ed",
])
_SYMPTOMS = _matcher([
    "symptôme", "symptômes", "symptom", "symptoms", "malade", "douleur", "j'ai mal", "mal à", "mal au", "fièvre", "toux", "nausée", "vertige",
    "sick", "pain", "fever", "cough", "hurts", "dizzy", "ألم", "وجع", "مريض", "حمى", "سخونية", "سعال", "3andi weja3", "weja3", "mrid",
])
_CLINIC = _matcher([
    "horaires", "horaire", "adresse", "ouvert", "fermé", "heures d'ouverture", "contact", "téléphone", "spécialités", "opening hours", "address",
    "phone number", "where are you", "عنوان", "مواعيد العمل", "ساعات العمل", "أين",
])


def urgency_of(symptoms: str) -> str:
    """"emergency", "urgent" or "routine" for a description of symptoms: by keywords, nothing else."""
    text = fold(symptoms)
    if EMERGENCY_SYMPTOMS.search(text):
        return "emergency"
    if URGENT_SYMPTOMS.search(text):
        return "urgent"
    return "routine"


def route_intent(message: str) -> str | None:
    """The healthcare tool a message asks for (as an intent name), or None. Order is the order of safety: a life-threatening symptom is
    triaged whatever else the message says, then a request for the emergency numbers, then an appointment, symptoms, the clinic's details."""
    text = fold(message)
    if EMERGENCY_SYMPTOMS.search(text):
        return "symptom_triage"
    if _EMERGENCY_NUMBERS.search(text):
        return "emergency_numbers"
    if _APPOINTMENT.search(text):
        return "appointment"
    if _SYMPTOMS.search(text):
        return "symptom_triage"
    if _CLINIC.search(text):
        return "clinic_info"
    return None
