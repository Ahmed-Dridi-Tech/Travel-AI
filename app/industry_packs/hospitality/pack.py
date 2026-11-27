"""The hospitality pack: the travel assistant Rihla started as, under a name. Its tools already exist; this only groups them."""

from app.industry_packs.base import IndustryPack

HOSPITALITY_PACK = IndustryPack(
    name="hospitality",
    display_name="Tourisme & Hôtellerie",
    description="Assistant de voyage: vols, hôtels, météo, taux de change, FAQ visa",
    # the names of TOOL_REGISTRY: flight_inquiry searches flights and records the request, faq answers the travel questions
    tools=["weather", "exchange_rate", "flight_inquiry", "hotel_search", "destination_info", "faq"],
    default_language="fr",
    system_prompt_addition="""
Tu es un assistant de voyage expert pour la Tunisie et les destinations internationales.
Tu réponds en français, anglais, arabe ou arabe tunisien selon la langue du client.
Tu ne réserves jamais directement — tu collectes les détails et crées une demande.
Pour les vols et hôtels tu proposes 2-3 options avec prix indicatifs.
""",
    inquiry_types=["flight", "hotel", "package"],
    workflow_trigger="inquiry_created",
)
