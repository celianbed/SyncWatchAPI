# services/visionnage_service.py — les requêtes signature du suivi de visionnage
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from models import Episode, Saison, Serie, SuivreSerie, VisionnerEpisode

# « À regarder ce soir » : seulement les séries commencées. Une série « à voir
# plus tard » n'y a pas sa place ; elle y entre dès qu'on coche un épisode
# (passer_en_cours).
STATUTS_CE_SOIR = ("en_cours",)
# Le calendrier annonce aussi les diffusions des séries qu'on compte regarder.
STATUTS_CALENDRIER = ("a_voir", "en_cours")


def passer_en_cours(db: Session, id_utilisateur: int, id_serie_de) -> None:
    """Une série « à voir » dont on coche un épisode est commencée : elle passe
    en cours. Sans cela, elle restait hors de « À regarder ce soir » pendant
    qu'on la regardait. `id_serie_de` : sous-requête de l'id de la série.
    Les autres statuts (terminée, en pause, abandonnée) sont un choix explicite :
    on n'y touche pas. Pas de commit : il revient à l'appelant.
    """
    db.execute(update(SuivreSerie).where(
        SuivreSerie.id_utilisateur == id_utilisateur,
        SuivreSerie.id_serie == id_serie_de,
        SuivreSerie.statut_suivi == "a_voir").values(statut_suivi="en_cours"))


def _episodes_vus(id_utilisateur: int):
    return select(VisionnerEpisode.id_episode).where(
        VisionnerEpisode.id_utilisateur == id_utilisateur)


def accueil(db: Session, id_utilisateur: int):
    """« À regarder ce soir » : le prochain épisode déjà diffusé de chaque
    série en cours, et la date du dernier épisode coché dans cette série.
    Renvoie des lignes (Episode, num_saison, Serie, derniere_vue).
    """
    rang = func.row_number().over(
        partition_by=Saison.id_serie,
        order_by=(Saison.num_saison, Episode.num_episode)).label("rang")
    candidats = (
        select(Episode.id_episode, rang)
        .join(Saison, Episode.id_saison == Saison.id_saison)
        .join(SuivreSerie, and_(
            SuivreSerie.id_serie == Saison.id_serie,
            SuivreSerie.id_utilisateur == id_utilisateur,
            SuivreSerie.statut_suivi.in_(STATUTS_CE_SOIR)))
        .where(Saison.num_saison > 0,
               Episode.id_episode.not_in(_episodes_vus(id_utilisateur)),
               Episode.date_diffusion.is_not(None),
               Episode.date_diffusion <= func.current_date())
        .subquery())
    vues = (
        select(Saison.id_serie,
               func.max(VisionnerEpisode.date_visionnage).label("derniere_vue"))
        .join(Episode, Episode.id_saison == Saison.id_saison)
        .join(VisionnerEpisode, VisionnerEpisode.id_episode == Episode.id_episode)
        .where(VisionnerEpisode.id_utilisateur == id_utilisateur)
        .group_by(Saison.id_serie)
        .subquery())

    return db.execute(
        select(Episode, Saison.num_saison, Serie, vues.c.derniere_vue)
        .join(candidats, candidats.c.id_episode == Episode.id_episode)
        .join(Saison, Episode.id_saison == Saison.id_saison)
        .join(Serie, Saison.id_serie == Serie.id_serie)
        .outerjoin(vues, vues.c.id_serie == Serie.id_serie)
        .where(candidats.c.rang == 1)
        .order_by(Serie.titre)).all()


def calendrier(db: Session, id_utilisateur: int, jours: int):
    """Diffusions à venir (aujourd'hui inclus) des séries suivies actives.

    Renvoie des lignes (Episode, num_saison, Serie) triées par date de diffusion.
    """
    return db.execute(
        select(Episode, Saison.num_saison, Serie)
        .join(Saison, Episode.id_saison == Saison.id_saison)
        .join(Serie, Saison.id_serie == Serie.id_serie)
        .join(SuivreSerie, and_(
            SuivreSerie.id_serie == Serie.id_serie,
            SuivreSerie.id_utilisateur == id_utilisateur,
            SuivreSerie.statut_suivi.in_(STATUTS_CALENDRIER)))
        .where(Episode.date_diffusion.is_not(None),
               Episode.date_diffusion >= func.current_date(),
               Episode.date_diffusion <= func.current_date() + jours)
        .order_by(Episode.date_diffusion, Serie.titre,
                  Saison.num_saison, Episode.num_episode)).all()
