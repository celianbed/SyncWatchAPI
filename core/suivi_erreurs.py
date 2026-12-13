# core/suivi_erreurs.py — Sentry, réglé pour ne rien emporter de personnel.
#
# Sentry 3 a remplacé `send_default_pii=False` par `data_collection`, dont les
# valeurs par défaut sont LARGES : adresse IP, corps des requêtes, paramètres
# d'URL, paramètres SQL, variables locales des fonctions. Son filtre automatique
# ne masque que des noms anglais (password, token, secret…) : nos champs
# `mot_de_passe`, `confirmation`, `jeton`, `adresse_mail` passeraient en clair.
#
# On n'envoie donc que la pile d'appels, le chemin de la requête et quelques
# en-têtes techniques : de quoi comprendre une erreur, rien sur la personne.
from typing import Any

# En-têtes utiles au diagnostic ; tous les autres partent en « [Filtered] »
# (dont Authorization et X-Forwarded-For, qui porte l'IP du client).
EN_TETES_AUTORISES = ["user-agent", "content-type", "content-length", "accept"]

COLLECTE_MINIMALE: dict[str, Any] = {
    "user_info": False,                       # ni IP ni identité
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "allowlist", "terms": EN_TETES_AUTORISES}},
    "http_bodies": [],                        # jamais les corps (mots de passe)
    "url_query_params": {"mode": "off"},      # ?jeton=… des liens de vérification
    "database_query_data": False,             # paramètres SQL : emails, hashs
    "stack_frame_variables": False,           # variables locales : mot_de_passe
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
}


def options_sentry(dsn: str, environnement: str) -> dict[str, Any]:
    return {
        "dsn": dsn,
        "environment": environnement,
        "traces_sample_rate": 0.1,
        "data_collection": COLLECTE_MINIMALE,
    }


def initialiser_sentry(dsn: str, environnement: str, **surcharges: Any) -> None:
    """À appeler AVANT la création de l'app FastAPI (sinon l'intégration est inactive).
    `surcharges` ne sert qu'aux tests (transport factice)."""
    import sentry_sdk
    sentry_sdk.init(**{**options_sentry(dsn, environnement), **surcharges})
