# api/taches.py — tâches déclenchées par un cron externe (cron-job.org, etc.)
#
# En hébergement gratuit (Render), le service s'endort : APScheduler ne peut pas
# garantir le job de 8 h. Un cron externe appelle ces endpoints à la place,
# authentifié par le header X-Cron-Secret.
import asyncio
import hmac
import logging
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, asynccontextmanager

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from core.config import settings
from db.database import SessionLocal
from services import notification_service
from services.tmdb_client import ClientTMDB

router = APIRouter()
journal = logging.getLogger(__name__)

# Un seul scan à la fois : deux crons rapprochés feraient sinon deux
# resynchronisations concurrentes des mêmes séries.
_scan_en_cours = threading.Lock()

FabriqueSession = Callable[[], AbstractContextManager[Session]]
FabriqueTMDB = Callable[[], AbstractAsyncContextManager[ClientTMDB]]


def verifier_secret(x_cron_secret: str = Header(default="")) -> None:
    if not settings.CRON_SECRET:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "CRON_SECRET non configuré.")
    # en octets : sur des str, compare_digest lève TypeError dès qu'un caractère
    # non ASCII se glisse dans l'en-tête — une 500 au lieu d'un 403
    if not hmac.compare_digest(x_cron_secret.encode("utf-8"),
                               settings.CRON_SECRET.encode("utf-8")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Secret invalide.")


@asynccontextmanager
async def _client_tmdb_dedie():
    # Pas le client partagé de l'app : son pool de connexions appartient à la
    # boucle de l'API, et le scan tourne dans une autre boucle.
    client = ClientTMDB()
    try:
        yield client
    finally:
        await client.fermer()


def fabrique_session() -> FabriqueSession:
    """Session du scan, qui survit à la requête. Surchargée dans les tests."""
    return SessionLocal


def fabrique_tmdb() -> FabriqueTMDB:
    """Client TMDB du scan. Surchargé dans les tests."""
    return _client_tmdb_dedie


@router.post("/scan-diffusions", status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(verifier_secret)])
def scan_diffusions(
    taches: BackgroundTasks,
    ouvrir_session: FabriqueSession = Depends(fabrique_session),
    ouvrir_tmdb: FabriqueTMDB = Depends(fabrique_tmdb),
):
    """Lance le pipeline quotidien (resynchronisation TMDB des séries suivies,
    puis notifications des épisodes diffusés aujourd'hui) et répond aussitôt.

    Le scan dure plusieurs minutes : le cron externe abandonne au bout de 30 s.
    Le résultat part dans les journaux, et une erreur dans Sentry.
    """
    taches.add_task(_executer_scan, ouvrir_session, ouvrir_tmdb)
    return {"statut": "lance"}


def _executer_scan(ouvrir_session: FabriqueSession, ouvrir_tmdb: FabriqueTMDB) -> None:
    # Fonction synchrone : Starlette l'exécute dans un thread, avec sa propre
    # boucle. Les requêtes SQL (synchrones) du scan ne gèlent donc plus l'API.
    if not _scan_en_cours.acquire(blocking=False):
        journal.warning("Scan des diffusions déjà en cours : appel ignoré")
        return
    try:
        series, notifications = asyncio.run(_scanner(ouvrir_session, ouvrir_tmdb))
        journal.info("Scan des diffusions : %d série(s) resynchronisée(s), "
                     "%d notification(s) créée(s)", series, notifications)
    except Exception:
        journal.exception("Scan des diffusions interrompu")
    finally:
        _scan_en_cours.release()


async def _scanner(ouvrir_session: FabriqueSession,
                   ouvrir_tmdb: FabriqueTMDB) -> tuple[int, int]:
    async with ouvrir_tmdb() as tmdb:
        with ouvrir_session() as db:
            return await notification_service.pipeline_quotidien(
                db, tmdb, notification_service.pousseur_par_defaut())
