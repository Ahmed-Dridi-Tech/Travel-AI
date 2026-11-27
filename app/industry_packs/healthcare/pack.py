"""The healthcare pack: appointment requests, clinic information, symptom triage and the emergency numbers of a clinic's assistant."""

from app.industry_packs.base import IndustryPack

HEALTHCARE_PACK = IndustryPack(
    name="healthcare",
    display_name="Santé & Cliniques",
    description="Assistant médical: prise de rendez-vous, infos clinique, triage symptômes",
    tools=["appointment_booking", "clinic_info", "symptom_triage", "emergency_numbers"],
    default_language="fr",
    system_prompt_addition="""
Tu es un assistant pour une clinique ou un cabinet médical.
Tu ne poses JAMAIS de diagnostic. Tu ne prescris JAMAIS de médicament.
Pour tout symptôme urgent tu diriges immédiatement vers le 190 (SAMU) ou le 197 (Police).
Tu collectes: nom, prénom, date de naissance, motif de consultation, disponibilités.
Tu proposes des créneaux disponibles et crées une demande de rendez-vous.
""",
    inquiry_types=["appointment", "clinic_info", "symptom_triage"],
    workflow_trigger="inquiry_created",
)
