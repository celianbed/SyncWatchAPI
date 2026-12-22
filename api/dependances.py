# api/dependances.py
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from core.securite import decoder_jeton_acces
from db.database import get_db
from models import Utilisateur
from services.cache import Cache
from services.email_service import Envoyeur, envoyeur_par_defaut
from services.tmdb_client import ClientTMDB

schema_oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/connexion")


def client_tmdb(request: Request) -> ClientTMDB:
    """Client TMDB partagé, créé au démarrage de l'app (voir lifespan dans main.py)."""
    return request.app.state.tmdb


def cache_partage(request: Request) -> Cache:
    """Cache clé/valeur partagé, créé au démarrage de l'app (lifespan, main.py)."""
    return request.app.state.cache


def envoyeur_mail() -> Envoyeur:
    """Canal d'envoi d'email — surchargeable dans les tests (voir conftest)."""
    return envoyeur_par_defaut()


def utilisateur_courant(
    jeton: str = Depends(schema_oauth2), db: Session = Depends(get_db)
) -> Utilisateur:
    """Résout le jeton Bearer en utilisateur ; 401 sinon."""
    decode = decoder_jeton_acces(jeton)
    if decode is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Session expirée, reconnecte-toi.",
            headers={"WWW-Authenticate": "Bearer"})
    id_utilisateur, version = decode
    utilisateur = db.get(Utilisateur, id_utilisateur)
    if utilisateur is not None and version != utilisateur.version_jeton:
        # jeton émis avant un changement de mot de passe : session révoquée
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Session expirée, reconnecte-toi.",
            headers={"WWW-Authenticate": "Bearer"})
    if utilisateur is None or utilisateur.statut_compte != "actif":
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Compte introuvable ou inactif",
            headers={"WWW-Authenticate": "Bearer"})
    return utilisateur
