# core/securite.py
import hashlib
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import bcrypt
import jwt

from core.config import settings

# bcrypt ne lit que les 72 premiers octets, et la version 5 lève une ValueError
# au-delà au lieu de tronquer : une erreur 500 pour qui colle un long mot de passe.
LIMITE_BCRYPT_OCTETS = 72


def hacher_mot_de_passe(mot_de_passe: str) -> str:
    return bcrypt.hashpw(mot_de_passe.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


@lru_cache(maxsize=1)
def _hash_factice() -> bytes:
    """Hash jetable, calculé une fois : sert à faire durer un échec autant qu'un essai réel."""
    return bcrypt.hashpw(b"compte-inexistant", bcrypt.gensalt())


def verifier_mot_de_passe(mot_de_passe: str, hash_stocke: str | None) -> bool:
    """Temps constant, que le compte existe ou non.

    Sans bcrypt, un échec sur un compte inexistant (ou un compte Google, sans
    mot de passe) répond en ~1 ms contre ~200 ms pour un vrai compte : le
    chronomètre trahirait ce que le message unique « Identifiants incorrects »
    cache. On paie donc toujours un bcrypt, sur un hash factice au besoin.
    """
    octets = mot_de_passe.encode("utf-8")
    trop_long = len(octets) > LIMITE_BCRYPT_OCTETS
    if not hash_stocke or trop_long:
        bcrypt.checkpw(octets[:LIMITE_BCRYPT_OCTETS], _hash_factice())
        return False
    return bcrypt.checkpw(octets, hash_stocke.encode("utf-8"))


def _decoder(jeton: str) -> dict | None:
    """Signature et expiration vérifiées ; algorithme figé (jamais celui de l'en-tête)."""
    try:
        return jwt.decode(jeton, settings.SECRET_KEY, algorithms=[settings.ALGORITHME_JWT],
                          options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        return None


def creer_jeton_acces(id_utilisateur: int, version: int = 0) -> str:
    """`version` = Utilisateur.version_jeton : l'incrémenter révoque tous les jetons émis."""
    expiration = datetime.now(timezone.utc) + timedelta(minutes=settings.DUREE_JETON_MINUTES)
    # "sub" doit être une chaîne (spec JWT)
    charge = {"sub": str(id_utilisateur), "exp": expiration, "type": "access", "ver": version}
    return jwt.encode(charge, settings.SECRET_KEY, algorithm=settings.ALGORITHME_JWT)


def decoder_jeton_acces(jeton: str) -> tuple[int, int] | None:
    """Renvoie (id utilisateur, version) portés par le jeton, ou None s'il est invalide/expiré.

    Un jeton émis avant l'introduction de la version n'en porte pas : il vaut
    version 0, celle de tous les comptes existants — aucune déconnexion forcée
    au déploiement, mais le premier reset de mot de passe le rend caduc.
    """
    charge = _decoder(jeton)
    # un jeton de vérification ou de reset (type dédié) ne doit pas servir de jeton d'accès
    if charge is None or charge.get("type") not in (None, "access"):
        return None
    try:
        return int(charge["sub"]), int(charge.get("ver", 0))
    except (TypeError, ValueError):
        return None


def creer_jeton_verification(id_utilisateur: int) -> str:
    """Jeton à usage unique porté par le lien de confirmation d'adresse mail."""
    expiration = datetime.now(timezone.utc) + timedelta(hours=settings.DUREE_JETON_VERIF_HEURES)
    charge = {"sub": str(id_utilisateur), "exp": expiration, "type": "verification"}
    return jwt.encode(charge, settings.SECRET_KEY, algorithm=settings.ALGORITHME_JWT)


def decoder_jeton_verification(jeton: str) -> int | None:
    """Renvoie l'id à vérifier porté par le jeton, ou None s'il est invalide/expiré/du mauvais type."""
    charge = _decoder(jeton)
    if charge is None or charge.get("type") != "verification":
        return None
    try:
        return int(charge["sub"])
    except ValueError:
        return None


def empreinte_mot_de_passe(hash_mdp: str | None) -> str:
    """Empreinte courte du hash courant. Insérée dans le jeton de reset : dès que le
    mot de passe change, l'empreinte change → le jeton devient invalide (usage unique)."""
    return hashlib.sha256((hash_mdp or "").encode("utf-8")).hexdigest()[:16]


def creer_jeton_reset(id_utilisateur: int, hash_mdp: str) -> str:
    """Jeton porté par le lien « mot de passe oublié » : court et à usage unique."""
    expiration = datetime.now(timezone.utc) + timedelta(minutes=settings.DUREE_JETON_RESET_MINUTES)
    charge = {"sub": str(id_utilisateur), "exp": expiration,
              "type": "reset", "emp": empreinte_mot_de_passe(hash_mdp)}
    return jwt.encode(charge, settings.SECRET_KEY, algorithm=settings.ALGORITHME_JWT)


def decoder_jeton_reset(jeton: str) -> tuple[int, str] | None:
    """Renvoie (id, empreinte) porté par le jeton, ou None s'il est invalide/expiré/du mauvais type."""
    charge = _decoder(jeton)
    if charge is None or charge.get("type") != "reset":
        return None
    try:
        return int(charge["sub"]), charge.get("emp", "")
    except ValueError:
        return None
