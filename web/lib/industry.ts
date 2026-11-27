/** Demo-grade multi-industry switch (display only): ?industry=medical shows "Dawa", ?industry=realestate shows "Aqar".
 *  Mirrors app/agent/prompts.py INDUSTRIES; the backend decides the persona the model actually uses. */
export type Industry = "travel" | "medical" | "realestate";

export interface IndustryProfile {
  key: Industry;
  name: string;
  welcome: string;
  tagline: string;
}

export const INDUSTRIES: Record<Industry, IndustryProfile> = {
  travel: {
    key: "travel",
    name: "Rihla",
    welcome: "Marhaba ! Je suis Rihla",
    tagline: "Votre assistant voyage pour la Tunisie. Posez-moi vos questions en français, anglais, arabe ou en dialecte tunisien.",
  },
  medical: {
    key: "medical",
    name: "Dawa",
    welcome: "Bonjour ! Je suis Dawa",
    tagline: "Votre assistant médical. Posez-moi vos questions en français, anglais, arabe ou en dialecte tunisien.",
  },
  realestate: {
    key: "realestate",
    name: "Aqar",
    welcome: "Bonjour ! Je suis Aqar",
    tagline: "Votre assistant immobilier. Posez-moi vos questions en français, anglais, arabe ou en dialecte tunisien.",
  },
};

/** Anything that is not one of the three keys (typo, repeated param, missing) is the travel assistant. */
export function parseIndustry(value: string | string[] | undefined | null): Industry {
  const raw = (Array.isArray(value) ? value[0] : value)?.trim().toLowerCase();
  return raw === "medical" || raw === "realestate" ? raw : "travel";
}
