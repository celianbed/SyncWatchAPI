# tests/test_taches.py

import contextlib
import logging
import threading
import time

import pytest
from sqlalchemy import select

from api import taches
from core.config import settings
from main import app
from models import Episode
from services import notification_service
from tests import faux_tmdb
from tests.faux_tmdb import REF_SERIE


def _entete(jeton):
    return {"Authorization": f"Bearer {jeton}"}


@pytest.fixture()
def secret_configure(monkeypatch):
    monkeypatch.setattr(settings, "CRON_SECRET", "secret-de-test")
    return {"X-Cron-Secret": "secret-de-test"}


@pytest.fixture(autouse=True)
def scan_sur_la_base_de_test(client, db, tmdb_faux):
    """Le scan ouvre sa propre session et son propre client TMDB : on lui donne
    ceux du test (la fixture client efface les surcharges en fin de test)."""
    app.dependency_overrides[taches.fabrique_session] = \
        lambda: lambda: contextlib.nullcontext(db)
    app.dependency_overrides[taches.fabrique_tmdb] = \
        lambda: lambda: contextlib.nullcontext(tmdb_faux)


@pytest.fixture()
def journal_scan(caplog):
    caplog.set_level(logging.INFO, logger="api.taches")
    return caplog


def _bilan(journal_scan):
    """Le dernier bilan journalisé : (séries resynchronisées, notifications créées)."""
    bilans = [r.args for r in journal_scan.records
              if r.name == "api.taches" and r.msg.startswith("Scan des diffusions :")]
    assert bilans, "aucun bilan de scan dans les journaux"
    return bilans[-1]


def test_secret_non_configure(client, monkeypatch):
    monkeypatch.setattr(settings, "CRON_SECRET", "")
    reponse = client.post("/taches/scan-diffusions",
                          headers={"X-Cron-Secret": "peu-importe"})
    assert reponse.status_code == 503


def test_mauvais_secret(client, secret_configure):
    assert client.post("/taches/scan-diffusions",
                       headers={"X-Cron-Secret": "faux"}).status_code == 403
    assert client.post("/taches/scan-diffusions").status_code == 403


def test_pipeline_complet(client, jeton, db, secret_configure, monkeypatch, aujourdhui,
                          journal_scan, tmdb_faux):
    """TMDB annonce S02E02 pour aujourd'hui : la resync met le cache à jour,
    le scan crée la notification."""
    client.post(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton))
    client.post("/appareils", headers=_entete(jeton),
                json={"jeton_notif": "fcm-1", "plateforme": "android"})
    # dans le cache, S02E02 n'a pas de date ; côté TMDB elle vient de tomber
    monkeypatch.setitem(faux_tmdb.SAISONS[2]["episodes"][1],
                        "air_date", aujourdhui.isoformat())

    tmdb_faux.compteurs.clear()
    reponse = client.post("/taches/scan-diffusions", headers=secret_configure)
    assert reponse.status_code == 202
    assert reponse.json() == {"statut": "lance"}
    assert _bilan(journal_scan) == (1, 1)
    # une seule lecture de la fiche, et S1 (2020, complète) n'est pas relue
    assert tmdb_faux.compteurs["get_serie"] == 1
    assert tmdb_faux.compteurs["get_saison"] == 1

    # le cache reflète bien la nouvelle date
    episode = db.scalar(select(Episode).where(Episode.reference_tmdb == 2002))
    assert episode.date_diffusion == aujourdhui

    notifications = client.get("/notifications", headers=_entete(jeton)).json()
    assert len(notifications) == 1
    assert "S02E02" in notifications[0]["contenu"]

    # rejouer le pipeline le même jour ne crée pas de doublon
    client.post("/taches/scan-diffusions", headers=secret_configure)
    assert _bilan(journal_scan) == (1, 0)


def test_sans_serie_suivie(client, secret_configure, journal_scan):
    reponse = client.post("/taches/scan-diffusions", headers=secret_configure)
    assert reponse.status_code == 202
    assert _bilan(journal_scan) == (0, 0)


def test_une_serie_en_echec_ne_bloque_pas_le_scan(client, jeton, secret_configure,
                                                   monkeypatch, journal_scan):
    """Une erreur pendant la resynchronisation d'une série est journalisée,
    et le scan des diffusions a quand même lieu."""
    from services import catalogue_service
    client.post(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton))

    async def en_panne(*args, **kwargs):
        raise RuntimeError("TMDB a renuméroté")
    monkeypatch.setattr(catalogue_service, "synchroniser_episodes", en_panne)

    reponse = client.post("/taches/scan-diffusions", headers=secret_configure)
    assert reponse.status_code == 202
    assert _bilan(journal_scan) == (1, 0)


def test_un_scan_qui_plante_part_dans_les_journaux(client, secret_configure,
                                                   monkeypatch, journal_scan):
    """Le scan tourne après la réponse : son erreur ne peut plus devenir une 500,
    elle doit être journalisée (donc envoyée à Sentry), pas avalée."""
    def en_panne(*args, **kwargs):
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(notification_service, "scanner_diffusions_du_jour", en_panne)

    assert client.post("/taches/scan-diffusions",
                       headers=secret_configure).status_code == 202
    erreurs = [r for r in journal_scan.records
               if r.name == "api.taches" and r.levelno == logging.ERROR]
    assert len(erreurs) == 1 and erreurs[0].exc_info is not None
    # le verrou est rendu : le scan suivant peut tourner
    assert not taches._scan_en_cours.locked()


def test_le_scan_ne_gele_pas_l_api(client, secret_configure, monkeypatch):
    """Régression (17/12/2026) : en prod, le scan dure plusieurs minutes. Exécuté
    dans la boucle de l'API, il la gelait de bout en bout : cron-job.org tombait
    en « délai d'attente » et /health mettait plusieurs secondes à répondre."""
    en_cours = threading.Event()
    liberer = threading.Event()

    async def resync_lente(db, tmdb):
        en_cours.set()
        liberer.wait(timeout=10)  # travail bloquant, comme les requêtes SQL synchrones
        return 0
    monkeypatch.setattr(notification_service, "resynchroniser_series_suivies",
                        resync_lente)

    scan = threading.Thread(target=client.post, args=("/taches/scan-diffusions",),
                            kwargs={"headers": secret_configure})
    scan.start()
    try:
        assert en_cours.wait(timeout=5), "le scan n'a pas démarré"
        debut = time.monotonic()
        assert client.get("/health").status_code == 200
        assert time.monotonic() - debut < 3, "l'API est gelée pendant le scan"
    finally:
        liberer.set()
        scan.join(timeout=15)
