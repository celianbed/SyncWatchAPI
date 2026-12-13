# tests/test_suivi_erreurs.py — ce que Sentry emporte d'une erreur réelle.
#
# Sentry 3 collecte large par défaut et ne filtre que des noms anglais : une
# erreur pendant une inscription aurait envoyé `mot_de_passe` en clair. On
# provoque ici une vraie erreur dans une route FastAPI, avec tout ce qu'une
# requête de l'app peut porter de sensible, et on lit ce qui partirait.
import json

import pytest
import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport
from sqlalchemy import create_engine, text

from core.suivi_erreurs import initialiser_sentry

MOT_DE_PASSE = "motdepasse-tres-secret"
JETON_LIEN = "jeton-du-lien-de-verification"
JETON_ACCES = "jeton-d-acces-bearer"
IP_CLIENT = "203.0.113.9"
EMAIL = "lea@example.com"


class TransportEspion(Transport):
    """Garde les envois au lieu de les poster chez Sentry."""

    def __init__(self, options=None):
        super().__init__(options)
        self.envois: list[str] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            self.envois.append(item.payload.get_bytes().decode("utf-8", "replace"))


@pytest.fixture()
def espion():
    transport = TransportEspion()
    initialiser_sentry("https://cle@o0.ingest.sentry.io/1", "test",
                       transport=transport, traces_sample_rate=0.0)
    yield transport
    sentry_sdk.init()  # désactive Sentry pour les tests suivants


def _app_qui_plante() -> FastAPI:
    # créée APRÈS l'init de Sentry, comme dans main.py
    app = FastAPI()
    moteur = create_engine("sqlite://")

    @app.post("/utilisateurs")
    async def inscrire(request: Request, jeton: str = ""):
        donnees = await request.json()
        mot_de_passe = donnees["mot_de_passe"]  # variable locale sensible  # noqa: F841
        with moteur.connect() as connexion:  # requête SQL paramétrée sensible
            connexion.execute(text("SELECT :adresse"), {"adresse": donnees["adresse_mail"]})
        raise RuntimeError("panne simulée")

    return app


def test_une_erreur_part_sans_aucune_donnee_personnelle(espion):
    client = TestClient(_app_qui_plante(), raise_server_exceptions=False)
    reponse = client.post(
        "/utilisateurs", params={"jeton": JETON_LIEN},
        json={"adresse_mail": EMAIL, "pseudo": "lea", "mot_de_passe": MOT_DE_PASSE},
        headers={"Authorization": f"Bearer {JETON_ACCES}",
                 "X-Forwarded-For": IP_CLIENT, "User-Agent": "SyncWatch/11"})
    assert reponse.status_code == 500
    sentry_sdk.flush()

    envoye = "\n".join(espion.envois)
    # l'erreur est bien remontée — sinon ce test ne prouverait rien
    assert "RuntimeError" in envoye and "panne simul" in envoye  # (é échappé en JSON)
    assert "SyncWatch/11" in envoye  # les en-têtes techniques restent utiles

    for secret in (MOT_DE_PASSE, JETON_LIEN, JETON_ACCES, IP_CLIENT, EMAIL):
        assert secret not in envoye, f"{secret!r} serait parti chez Sentry"


def test_la_collecte_est_bien_celle_demandee(espion):
    # garde-fou : une future version de Sentry qui ignorerait l'option
    collecte = sentry_sdk.get_client().options["data_collection"]
    assert collecte["user_info"] is False
    assert collecte["http_bodies"] == []
    assert collecte["stack_frame_variables"] is False
    assert collecte["database_query_data"] is False
    assert collecte["url_query_params"]["mode"] == "off"
    assert json.dumps(collecte)  # sérialisable, donc bien résolue
