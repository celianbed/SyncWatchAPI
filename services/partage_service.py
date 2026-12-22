# services/partage_service.py — les liens courts de syncwatch.fr.
#
#   /u/{pseudo}         un profil (?i=1 : une invitation)
#   /s/{ref}  /f/{ref}  une série, un film (référence TMDB)
#   /c/{id}-{signature} une collection publique
#
# Ces formes sont figées : des liens déjà envoyés et l'app publiée en dépendent
# (lib/util/liens.dart côté app).
import hashlib
import hmac
from urllib.parse import quote

from core.config import settings


def lien_profil(pseudo: str) -> str:
    # un pseudo admet espaces et accents
    return f"{settings.URL_PUBLIQUE}/u/{quote(pseudo, safe='')}"


def signature_collection(id_collection: int) -> str:
    """Rend le lien impossible à deviner.

    Les ids se suivent : sans elle, n'importe qui aurait listé toutes les
    collections publiques sans compte, en essayant /c/1, /c/2…
    """
    return hmac.new(settings.SECRET_KEY.encode(), f"collection:{id_collection}".encode(),
                    hashlib.sha256).hexdigest()[:16]


def lien_collection(id_collection: int) -> str:
    return f"{settings.URL_PUBLIQUE}/c/{id_collection}-{signature_collection(id_collection)}"


def id_collection_signee(cle: str) -> int | None:
    """L'id d'une clé « 12-9f3c… », ou None si la signature est fausse."""
    id_, _, signature = cle.partition("-")
    # isascii : int() et isdigit() acceptent aussi les chiffres d'autres écritures
    if not (id_.isascii() and id_.isdigit() and len(id_) <= 9 and signature.isascii()):
        return None
    if not hmac.compare_digest(signature, signature_collection(int(id_))):
        return None
    return int(id_)
