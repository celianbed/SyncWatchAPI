# tests/conftest.py
import sys
from pathlib import Path

# racine du dépôt, pour que les imports absolus (core, db, models, ...) fonctionnent
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from api.dependances import cache_partage, client_tmdb, envoyeur_mail
from core.config import settings

# Le .env local peut contenir le compte de service Firebase : sans ça, les tests
# enverraient de vrais push FCM (réseau) vers des jetons factices.
settings.FIREBASE_CREDENTIALS_JSON = ""
settings.RATE_LIMIT_ACTIF = False  # les tests enchaînent les appels : pas de 429

from core.limitation import limiteur  # noqa: E402
from db.database import Base, get_db  # noqa: E402
from main import app  # noqa: E402

limiteur.enabled = False  # ceinture + bretelles (quel que soit l'ordre d'import)
from models import Utilisateur  # noqa: E402
from tests.faux_cache import FauxCache  # noqa: E402
from tests.faux_tmdb import FauxClientTMDB  # noqa: E402

# base de test dédiée : même serveur Postgres, nom suffixé _test
URL_TEST = make_url(settings.DATABASE_URL).set(database="sync_watch_test")


@pytest.fixture(scope="session")
def moteur():
    """Crée la base de test (si absente) et son schéma, détruit le schéma à la fin."""
    moteur_admin = create_engine(URL_TEST.set(database="postgres"),
                                 isolation_level="AUTOCOMMIT")
    with moteur_admin.connect() as connexion:
        existe = connexion.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :nom"),
            {"nom": URL_TEST.database}).scalar()
        if not existe:
            connexion.execute(text(f'CREATE DATABASE "{URL_TEST.database}"'))
    moteur_admin.dispose()

    moteur = create_engine(URL_TEST)
    Base.metadata.create_all(moteur)
    yield moteur
    Base.metadata.drop_all(moteur)
    moteur.dispose()


@pytest.fixture()
def db(moteur):
    """Session liée à une transaction annulée en fin de test : la base reste vierge."""
    connexion = moteur.connect()
    transaction = connexion.begin()
    session = Session(bind=connexion, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connexion.close()


@pytest.fixture()
def aujourdhui(db):
    """Date du jour selon Postgres (même source que les requêtes SQL) — évite les
    décalages avec l'heure locale, donc des tests non flaky quel que soit le fuseau."""
    return db.scalar(select(func.current_date()))


@pytest.fixture()
def paris_a_10h(monkeypatch):
    """Le scan des diffusions ne notifie qu'en journée, à l'heure de Paris : on
    fige l'horloge à 10 h aujourd'hui, pour des tests indépendants de l'heure."""
    from services import notification_service
    maintenant = datetime.now(notification_service.FUSEAU_UTILISATEURS).replace(
        hour=10, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(notification_service, "_maintenant", lambda: maintenant)
    return maintenant


@pytest.fixture()
def hier(paris_a_10h):
    """La veille à Paris : la date TMDB des épisodes que le scan notifie."""
    return paris_a_10h.date() - timedelta(days=1)


@pytest.fixture()
def tmdb_faux():
    """Doublure du client TMDB : réponses figées, aucun appel réseau."""
    return FauxClientTMDB()


@pytest.fixture()
def faux_cache():
    """Cache en mémoire, vide à chaque test : aucun Redis, aucune fuite entre tests."""
    return FauxCache()


class EnvoyeurMemoire:
    """Doublure de l'envoyeur d'email : capture les messages au lieu de les envoyer."""

    def __init__(self):
        self.messages = []  # liste de (destinataire, sujet, corps_texte, corps_html)

    def envoyer(self, destinataire, sujet, corps_texte, corps_html=None):
        self.messages.append((destinataire, sujet, corps_texte, corps_html))


@pytest.fixture()
def envoyeur():
    """Envoyeur d'email en mémoire, exposé pour inspecter les mails de vérification."""
    return EnvoyeurMemoire()


@pytest.fixture()
def client(db, tmdb_faux, envoyeur, faux_cache):
    """Client HTTP de test branché sur la session transactionnelle ci-dessus."""
    def _get_db_test():
        yield db

    app.dependency_overrides[get_db] = _get_db_test
    app.dependency_overrides[client_tmdb] = lambda: tmdb_faux
    app.dependency_overrides[cache_partage] = lambda: faux_cache
    app.dependency_overrides[envoyeur_mail] = lambda: envoyeur
    with TestClient(app) as client_test:
        yield client_test
    app.dependency_overrides.clear()


DONNEES_INSCRIPTION = {
    "adresse_mail": "celian@example.com",
    "pseudo": "celian",
    "mot_de_passe": "motdepasse123",
}


@pytest.fixture()
def inscrire(client, db):
    """Factory : inscrit un utilisateur (par défaut DONNEES_INSCRIPTION) et renvoie la réponse.

    Marque le compte comme vérifié par défaut (la plupart des tests veulent un
    utilisateur exploitable) ; passer `verifier=False` pour tester le flux de
    confirmation d'adresse mail.
    """
    def _inscrire(verifier=True, **surcharges):
        donnees = {**DONNEES_INSCRIPTION, **surcharges}
        reponse = client.post("/utilisateurs", json=donnees)
        # la réponse ne porte plus l'id (anti-énumération) : on retrouve par l'adresse
        if verifier and reponse.status_code == 202:
            utilisateur = db.scalar(select(Utilisateur).where(
                Utilisateur.adresse_mail == donnees["adresse_mail"]))
            if utilisateur is not None:
                utilisateur.est_verifie = True
                db.commit()
        return reponse
    return _inscrire


@pytest.fixture()
def jeton(client, inscrire):
    """Utilisateur inscrit + connecté : renvoie son jeton d'accès."""
    inscrire()
    reponse = client.post("/auth/connexion", data={
        "username": DONNEES_INSCRIPTION["pseudo"],
        "password": DONNEES_INSCRIPTION["mot_de_passe"]})
    return reponse.json()["access_token"]


@pytest.fixture()
def client_connecte(client, jeton):
    """Client dont chaque requête porte le jeton.

    Les routes de catalogue (recherche, fiches, plateformes, similaires) ne
    sont plus publiques : elles ne servent que l'app, toujours authentifiée.
    """
    client.headers["Authorization"] = f"Bearer {jeton}"
    return client
