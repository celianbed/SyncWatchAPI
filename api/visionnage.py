# api/visionnage.py — marquage vu/non-vu des épisodes et saisons
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, func, literal, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from api.communs import get_ou_404
from api.dependances import utilisateur_courant
from db.database import get_db
from models import Episode, Saison, Utilisateur, VisionnerEpisode
from schemas.visionnage import EpisodeVu, SaisonNonVue, SaisonVue
from services import visionnage_service

router = APIRouter()


@router.post("/episodes/{id_episode}/vu", response_model=EpisodeVu,
             status_code=status.HTTP_201_CREATED)
def marquer_episode_vu(
    id_episode: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Marque un épisode vu ; re-marquer compte un revisionnage."""
    get_ou_404(db, Episode, id_episode, "Épisode introuvable.")

    requete = insert(VisionnerEpisode).values(
        id_utilisateur=utilisateur.id_utilisateur, id_episode=id_episode)
    db.execute(requete.on_conflict_do_update(
        index_elements=["id_utilisateur", "id_episode"],
        set_={"nombre_revisionnage": VisionnerEpisode.nombre_revisionnage + 1,
              "date_visionnage": func.now()}))
    visionnage_service.passer_en_cours(
        db, utilisateur.id_utilisateur,
        select(Saison.id_serie).join(Episode, Episode.id_saison == Saison.id_saison)
        .where(Episode.id_episode == id_episode).scalar_subquery())
    db.commit()
    return db.get(VisionnerEpisode, {"id_utilisateur": utilisateur.id_utilisateur,
                                     "id_episode": id_episode})


@router.delete("/episodes/{id_episode}/vu", status_code=status.HTTP_204_NO_CONTENT)
def retirer_episode_vu(
    id_episode: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    vu = get_ou_404(db, VisionnerEpisode,
                    {"id_utilisateur": utilisateur.id_utilisateur, "id_episode": id_episode},
                    "Épisode non marqué comme vu.")
    db.delete(vu)
    db.commit()


@router.post("/episodes/{id_episode}/vu-jusqu-ici", response_model=SaisonVue)
def marquer_vu_jusqu_ici(
    id_episode: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """« J'en suis là » : marque vus cet épisode et tous ceux d'avant, saisons
    précédentes comprises. Sans cette route, commencer SyncWatch au milieu d'une
    série demandait de cocher chaque épisode.

    Les épisodes déjà vus gardent leur date et leur compteur. Les hors-série
    (saison 0) ne sont pas « avant » la saison 1 : ils restent à part.
    """
    cible = db.execute(
        select(Saison.id_serie, Saison.num_saison, Episode.num_episode)
        .join(Episode, Episode.id_saison == Saison.id_saison)
        .where(Episode.id_episode == id_episode)).one_or_none()
    if cible is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Épisode introuvable.")

    jusqu_ici = (
        select(literal(utilisateur.id_utilisateur), Episode.id_episode)
        .join(Saison, Episode.id_saison == Saison.id_saison)
        .where(Saison.id_serie == cible.id_serie,
               Saison.num_saison > 0 if cible.num_saison > 0 else Saison.num_saison == 0,
               tuple_(Saison.num_saison, Episode.num_episode)
               <= (cible.num_saison, cible.num_episode),
               Episode.date_diffusion.is_not(None),
               Episode.date_diffusion <= func.current_date()))
    resultat = db.execute(insert(VisionnerEpisode).from_select(
        ["id_utilisateur", "id_episode"], jusqu_ici).on_conflict_do_nothing())
    if resultat.rowcount:
        visionnage_service.passer_en_cours(db, utilisateur.id_utilisateur, cible.id_serie)
    db.commit()
    return SaisonVue(episodes_marques=resultat.rowcount)


@router.post("/saisons/{id_saison}/vu", response_model=SaisonVue)
def marquer_saison_vue(
    id_saison: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Marque vus tous les épisodes déjà diffusés de la saison (les vus restent vus)."""
    get_ou_404(db, Saison, id_saison, "Saison introuvable.")

    diffusees = (select(literal(utilisateur.id_utilisateur), Episode.id_episode)
                 .where(Episode.id_saison == id_saison,
                        Episode.date_diffusion.is_not(None),
                        Episode.date_diffusion <= func.current_date()))
    resultat = db.execute(insert(VisionnerEpisode).from_select(
        ["id_utilisateur", "id_episode"], diffusees).on_conflict_do_nothing())
    if resultat.rowcount:
        visionnage_service.passer_en_cours(
            db, utilisateur.id_utilisateur,
            select(Saison.id_serie).where(Saison.id_saison == id_saison).scalar_subquery())
    db.commit()
    return SaisonVue(episodes_marques=resultat.rowcount)


@router.delete("/saisons/{id_saison}/vu", response_model=SaisonNonVue)
def retirer_saison_vue(
    id_saison: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Défait un « tout marquer vu » : la saison entière redevient non vue.
    Sans cette route, un clic sur « Tout marquer vu » était définitif."""
    get_ou_404(db, Saison, id_saison, "Saison introuvable.")

    de_la_saison = select(Episode.id_episode).where(Episode.id_saison == id_saison)
    resultat = db.execute(delete(VisionnerEpisode).where(
        VisionnerEpisode.id_utilisateur == utilisateur.id_utilisateur,
        VisionnerEpisode.id_episode.in_(de_la_saison)))
    db.commit()
    return SaisonNonVue(episodes_retires=resultat.rowcount)
