# core/limitation.py — limitation de débit (anti brute-force / anti email bombing)
from fastapi import FastAPI, HTTPException, Request, status
from limits import parse
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from core.config import settings


def ip_client(request: Request) -> str:
    """Adresse IP de l'appelant, impossible à falsifier derrière nos proxys.

    Chaque proxy *ajoute* à droite de X-Forwarded-For l'adresse de qui lui
    parle, sans rien effacer de ce que le client a pu écrire à gauche. Seules
    les entrées posées par nos propres proxys sont donc fiables : l'entrée
    numéro NB_PROXIES_DE_CONFIANCE en partant de la droite.

    Sur Render : client → Cloudflare → proxy Render → app. Cloudflare ajoute
    l'IP du client, puis Render celle du nœud Cloudflare : la bonne valeur est
    l'avant-dernière (NB_PROXIES_DE_CONFIANCE=2). Prendre la première, comme le
    fait uvicorn avec --forwarded-allow-ips='*', laissait le client choisir son
    IP à chaque requête — et donc remettre ses compteurs à zéro.
    """
    n = settings.NB_PROXIES_DE_CONFIANCE
    if n > 0:
        entrees = [e.strip()
                   for valeur in request.headers.getlist("x-forwarded-for")
                   for e in valeur.split(",") if e.strip()]
        if len(entrees) >= n:
            return entrees[-n]
    # en direct (local, tests) — ou requête qui n'a pas traversé la chaîne attendue
    return request.client.host if request.client else "inconnu"


# Filet global appliqué à TOUTES les routes par SlowAPIMiddleware (y compris celles
# qu'on n'a pas décorées). Large pour un usage normal de l'app, mais coupe le
# martèlement automatisé.
LIMITE_GLOBALE = "120/minute"

# Clé = adresse IP de l'appelant. `enabled` permet de neutraliser la limitation
# dans les tests (settings.RATE_LIMIT_ACTIF = False, cf. conftest).
limiteur = Limiter(key_func=ip_client, enabled=settings.RATE_LIMIT_ACTIF,
                   default_limits=[LIMITE_GLOBALE])

# Quotas par endpoint sensible, exprimés en syntaxe slowapi.
#
# Connexion : doit rester compatible avec le sondage de l'app pendant l'attente de
# vérification (il appelle /auth/connexion toutes les 5 s, soit 12/min) — d'où la
# marge. 30/min coupe malgré tout le brute-force de plusieurs ordres de grandeur,
# d'autant que bcrypt rend chaque essai coûteux.
LIMITE_CONNEXION = "30/minute"      # brute-force de mots de passe
LIMITE_INSCRIPTION = "5/hour"       # création massive de comptes
LIMITE_ENVOI_MAIL = "3/hour"        # email bombing + quota Brevo
# Recherche : publique et non authentifiée, chaque appel coûte une requête TMDB
# (quota TMDB + CPU Render) → plus strict que le filet global.
LIMITE_RECHERCHE = "30/minute"
# Exploration (rangées de l'accueil, listes « Voir tout ») : l'accueil en charge
# une dizaine d'un coup et le défilement infini une par page. Presque toujours
# servies par le cache : un quota plus large suffit à couper l'abus.
LIMITE_EXPLORATION = "90/minute"
# Pages web de partage : ouvertes sans compte, chacune interroge la base.
LIMITE_PARTAGE = "60/minute"


# ── Quotas par cible (adresse mail, identifiant) ─────────────────────────────
#
# Une limite par IP ne protège pas la *cible* : un attaquant qui dispose de
# nombreuses adresses (proxys, botnet) peut toujours inonder une même boîte
# mail ou essayer des mots de passe sur un même compte. Ces quotas-là comptent
# par cible, quelle que soit l'origine des requêtes.
#
# Ils s'appliquent que le compte existe ou non : le 429 ne révèle donc rien.

# Mails sortants vers une même adresse (inscription, renvoi, mot de passe oublié)
LIMITE_MAILS_PAR_ADRESSE = parse("5 per hour")
# Échecs de connexion sur un même identifiant. Contrepartie assumée : un tiers
# peut bloquer la connexion par mot de passe d'un compte pendant 15 min (Google
# et Apple restent ouverts) — c'est le prix d'un brute-force distribué impossible.
LIMITE_ECHECS_CONNEXION = parse("10 per 15 minutes")

_quotas_cibles = MovingWindowRateLimiter(MemoryStorage())


def _cle(cible: str) -> str:
    # l'adresse et le pseudo se comparent tels quels en base, mais la casse ne
    # doit pas offrir de compteurs neufs : « Lea@x.fr » et « lea@x.fr » comptent ensemble
    return cible.strip().lower()


def quota_cible_atteint(limite, espace: str, cible: str) -> bool:
    """Le quota de `cible` est-il déjà épuisé ? (ne consomme rien)"""
    return settings.RATE_LIMIT_ACTIF and not _quotas_cibles.test(limite, espace, _cle(cible))


def consommer_quota_cible(limite, espace: str, cible: str) -> bool:
    """Consomme une unité ; False si le quota était déjà épuisé."""
    if not settings.RATE_LIMIT_ACTIF:
        return True
    return _quotas_cibles.hit(limite, espace, _cle(cible))


def exiger_quota_mail(adresse: str) -> None:
    """429 si cette adresse a déjà reçu trop de mails récemment."""
    if not consommer_quota_cible(LIMITE_MAILS_PAR_ADRESSE, "mail", adresse):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Trop de demandes pour cette adresse. Réessaie dans une heure.")


def reinitialiser_quotas_cibles() -> None:
    """Remet les compteurs par cible à zéro (tests)."""
    _quotas_cibles.storage.reset()


def brancher_limitation(app: FastAPI) -> None:
    """Branche la limitation sur l'application : réponse 429 au-delà des quotas.

    Le middleware applique LIMITE_GLOBALE à *toutes* les routes ; les décorateurs
    `@limiteur.limit(...)` posent en plus les quotas spécifiques.
    """
    app.state.limiter = limiteur
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)
