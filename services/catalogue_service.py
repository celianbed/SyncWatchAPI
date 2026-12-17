# services/catalogue_service.py — cache catalogue : upsert à la demande depuis TMDB
#
# Les fonctions async sont appelées depuis des routes async : leur SQL passe
# par `en_thread`, sinon chaque requête gèlerait toute l'API (voir CLAUDE.md).
import asyncio
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.concurrence import en_thread
from core.config import settings
from models import (Acteur, CastingFilm, CastingSerie, Episode, Film, Genre,
                    Saison, Serie, categoriser_film, categoriser_serie)
from services.tmdb_client import ClientTMDB


def _date_ou_none(valeur: str | None) -> date | None:
    # TMDB renvoie parfois "" au lieu d'omettre la date
    return date.fromisoformat(valeur) if valeur else None


def upsert_serie(db: Session, donnees: dict) -> Serie:
    """Insère ou rafraîchit une série (+ ses genres) depuis une fiche TMDB."""
    valeurs = {
        "reference_tmdb": donnees["id"],
        "titre": donnees.get("name") or "",
        "titre_original": donnees.get("original_name"),
        "synopsis": donnees.get("overview"),
        "affiche": donnees.get("poster_path"),
        "image_de_fond": donnees.get("backdrop_path"),
        "statut_diffusion": donnees.get("status"),
        "date_premiere_diffusion": _date_ou_none(donnees.get("first_air_date")),
        "note_moyenne_tmdb": donnees.get("vote_average"),
    }
    requete = insert(Serie).values(**valeurs).on_conflict_do_update(
        index_elements=["reference_tmdb"],
        set_={**valeurs, "date_maj_cache": func.now()},
    ).returning(Serie.id_serie)
    id_serie = db.scalar(requete)

    _associer_genres(db, categoriser_serie, "id_serie", id_serie, donnees.get("genres", []))
    _associer_casting(db, CastingSerie, "id_serie", id_serie, donnees.get("credits"))
    db.commit()
    return db.get(Serie, id_serie)


# On ne garde que les têtes d'affiche : au-delà, TMDB descend vers des rôles
# d'une réplique, sans intérêt pour la fiche ni pour le croisement « déjà vu ».
TETES_D_AFFICHE = 12


def _associer_casting(db: Session, table, colonne_cible: str, id_cible: int,
                      credits: dict | None) -> None:
    """Enregistre la distribution d'un titre, si TMDB l'a jointe à la fiche.

    Sans `append_to_response=credits`, `credits` est absent : on ne touche
    alors à rien, plutôt que d'effacer une distribution déjà connue.
    """
    if not credits:
        return
    classes = sorted(
        (p for p in credits.get("cast", []) if p.get("id") and p.get("name")),
        key=lambda p: p.get("order", 999))
    # TMDB liste la même personne plusieurs fois quand elle tient deux rôles
    # (jumeaux, anthologie, doublage d'animation) : sans déduplication, la
    # clé primaire (titre, acteur) est violée et toute la mise en cache échoue.
    # On garde la première occurrence, celle dont l'`order` est le meilleur.
    vus: set[int] = set()
    distribution = []
    for p in classes:
        if p["id"] not in vus:
            vus.add(p["id"])
            distribution.append(p)
        if len(distribution) == TETES_D_AFFICHE:
            break
    if not distribution:
        return

    db.execute(insert(Acteur).values([
        {"id_acteur": p["id"], "nom": p["name"], "photo": p.get("profile_path")}
        for p in distribution
    ]).on_conflict_do_update(
        index_elements=["id_acteur"],
        # sans quoi un nom corrigé chez TMDB (mariage, orthographe) resterait
        # figé à sa première insertion, contrairement aux fiches série et film
        set_={"nom": insert(Acteur).excluded.nom,
              "photo": insert(Acteur).excluded.photo}))

    # la distribution d'un titre peut changer (personnages renommés, ordre
    # revu) : on remplace plutôt que d'accumuler.
    db.execute(delete(table).where(getattr(table, colonne_cible) == id_cible))
    db.execute(insert(table).values([
        {colonne_cible: id_cible, "id_acteur": p["id"],
         "personnage": (p.get("character") or None), "ordre": p.get("order", 0)}
        for p in distribution
    ]))


def _associer_genres(db: Session, table_association, colonne_cible: str,
                     id_cible: int, genres: list[dict]) -> None:
    if not genres:
        return
    db.execute(insert(Genre).values(
        [{"id_genre": g["id"], "libelle": g["name"]} for g in genres]
    ).on_conflict_do_nothing(index_elements=["id_genre"]))
    db.execute(insert(table_association).values(
        [{colonne_cible: id_cible, "id_genre": g["id"]} for g in genres]
    ).on_conflict_do_nothing())


def upsert_film(db: Session, donnees: dict) -> Film:
    """Insère ou rafraîchit un film (+ ses genres) depuis une fiche TMDB."""
    valeurs = {
        "reference_tmdb": donnees["id"],
        "titre": donnees.get("title") or "",
        "titre_original": donnees.get("original_title"),
        "synopsis": donnees.get("overview"),
        "affiche": donnees.get("poster_path"),
        "duree": donnees.get("runtime"),
        "date_sortie": _date_ou_none(donnees.get("release_date")),
        "note_moyenne_tmdb": donnees.get("vote_average"),
    }
    requete = insert(Film).values(**valeurs).on_conflict_do_update(
        index_elements=["reference_tmdb"],
        set_={**valeurs, "date_maj_cache": func.now()},
    ).returning(Film.id_film)
    id_film = db.scalar(requete)

    _associer_genres(db, categoriser_film, "id_film", id_film, donnees.get("genres", []))
    _associer_casting(db, CastingFilm, "id_film", id_film, donnees.get("credits"))
    db.commit()
    return db.get(Film, id_film)


def _en_cache(db: Session, modele, reference_tmdb: int):
    """(ligne du cache ou None, fraîche ?) en une seule requête.

    L'âge est mesuré par l'horloge de la BDD (func.now()), pas datetime.now()
    du process : un décalage de fuseau fausserait la fenêtre de fraîcheur.
    """
    ligne = db.execute(
        select(modele, func.now() - modele.date_maj_cache)
        .where(modele.reference_tmdb == reference_tmdb)).first()
    if ligne is None:
        return None, False
    titre, age = ligne
    return titre, age is not None and age < timedelta(hours=settings.DUREE_CACHE_HEURES)


async def obtenir_film(db: Session, tmdb: ClientTMDB, reference_tmdb: int) -> Film | None:
    """Renvoie le film du cache si frais, sinon le (re)charge depuis TMDB."""
    film, frais = await en_thread(_en_cache, db, Film, reference_tmdb)
    if frais:
        return film
    donnees = await tmdb.get_film(reference_tmdb, append="credits")
    if donnees is None:
        return film
    return await en_thread(upsert_film, db, donnees)


async def obtenir_serie(db: Session, tmdb: ClientTMDB, reference_tmdb: int) -> Serie | None:
    """Renvoie la série du cache si fraîche, sinon la (re)charge depuis TMDB.

    Si TMDB ne connaît pas la référence : None (ou le cache périmé s'il existe).
    """
    serie, fraiche = await en_thread(_en_cache, db, Serie, reference_tmdb)
    if fraiche:
        return serie
    donnees = await tmdb.get_serie(reference_tmdb, append="credits")
    if donnees is None:
        return serie
    return await en_thread(upsert_serie, db, donnees)


def _reprendre_saison_recreee(db: Session, id_serie: int, num_saison: int,
                             reference_tmdb: int) -> None:
    """Même garde que _liberer_numeros, pour les saisons : si TMDB a recréé une
    saison sous un nouvel id, la ligne existante prend ce nouvel id (et garde
    ses épisodes) au lieu de heurter uq_saison_numero."""
    if db.scalar(select(Saison.id_saison).where(Saison.reference_tmdb == reference_tmdb)):
        return
    occupante = db.scalar(select(Saison).where(
        Saison.id_serie == id_serie, Saison.num_saison == num_saison)
        .execution_options(populate_existing=True))
    if occupante is not None:
        occupante.reference_tmdb = reference_tmdb
        db.flush()


def _liberer_numeros(db: Session, id_saison: int, lignes: list[dict]) -> None:
    """Prépare l'upsert des épisodes d'une saison quand TMDB les a renumérotés.

    L'upsert se fait sur reference_tmdb, mais (id_saison, num_episode) est
    unique aussi, et Postgres vérifie cette contrainte ligne par ligne : si
    TMDB échange les numéros de deux épisodes (vu en prod sur Chicago Med S12,
    épisodes 5 et 6), la première ligne réécrite heurte la seconde et toute
    la synchronisation échoue.
    """
    ref_par_numero = {ligne["num_episode"]: ligne["reference_tmdb"] for ligne in lignes}
    numero_par_ref = {ref: num for num, ref in ref_par_numero.items()}
    refs = set(numero_par_ref)
    connues = set(db.scalars(select(Episode.reference_tmdb)
                             .where(Episode.reference_tmdb.in_(refs))))

    # Un épisode que TMDB ne liste plus, à un numéro repris par un id inconnu :
    # c'est le même épisode recréé sous un autre id. Il prend le nouvel id,
    # ce qui garde les visionnages, avis et notifications qui s'y rattachent.
    # populate_existing : l'upsert des saisons précédentes passe par du SQL
    # direct, que les objets déjà chargés dans la session ignorent.
    for episode in db.scalars(select(Episode).where(
            Episode.id_saison == id_saison, Episode.reference_tmdb.not_in(refs))
            .execution_options(populate_existing=True)):
        ref = ref_par_numero.get(episode.num_episode)
        if ref is not None and ref not in connues:
            episode.reference_tmdb = ref
            connues.add(ref)
    db.flush()

    # Les épisodes qui changent de place sont garés sur des numéros négatifs,
    # que TMDB n'emploie jamais ; l'upsert qui suit leur rend le bon numéro.
    deplaces = [episode for episode in db.scalars(
                    select(Episode).where(Episode.reference_tmdb.in_(refs))
                    .execution_options(populate_existing=True))
                if (episode.id_saison, episode.num_episode)
                != (id_saison, numero_par_ref[episode.reference_tmdb])]
    for rang, episode in enumerate(deplaces, start=1):
        episode.num_episode = -rang
    db.flush()


# Une saison dont tous les épisodes sont sortis depuis plus longtemps que ça
# ne bouge plus guère : la resynchronisation quotidienne ne la relit pas.
JOURS_SAISON_VIVANTE = 30


def _saisons_a_relire(db: Session, id_serie: int, resumes: list[dict]) -> list[dict]:
    """Parmi les saisons annoncées par TMDB, celles qui peuvent encore changer.

    Relue : une saison inconnue du cache (nouvelle, ou recréée sous un autre id),
    une saison dont TMDB annonce un autre nombre d'épisodes que le cache, et une
    saison qui a un épisode sans date ou sorti il y a moins de JOURS_SAISON_VIVANTE
    jours. Les autres, terminées et complètes, sont laissées telles quelles.
    """
    etat = {ref: (nombre, vivante) for ref, nombre, vivante in db.execute(
        select(Saison.reference_tmdb,
               func.count(Episode.id_episode),
               # sans épisode en cache, la jointure donne une date NULL : vivante
               func.bool_or(or_(
                   Episode.date_diffusion.is_(None),
                   Episode.date_diffusion >= func.current_date() - JOURS_SAISON_VIVANTE)))
        .outerjoin(Episode, Episode.id_saison == Saison.id_saison)
        .where(Saison.id_serie == id_serie)
        .group_by(Saison.reference_tmdb))}

    a_relire = []
    for resume in resumes:
        connue = etat.get(resume["id"])
        if (connue is None
                or resume.get("episode_count") != connue[0]  # absent : on relit
                or connue[1]):
            a_relire.append(resume)
    return a_relire


# Saisons lues en même temps chez TMDB : assez pour ne pas les attendre une
# à une, assez peu pour rester loin de son quota (~40 requêtes par seconde).
SAISONS_EN_PARALLELE = 5


async def synchroniser_episodes(db: Session, tmdb: ClientTMDB, serie: Serie,
                                detail: dict | None = None,
                                seulement_vivantes: bool = False) -> None:
    """Upserte les saisons et les épisodes d'une série.

    Appelé quand un utilisateur suit la série (tout est relu : c'est le seul cas
    où le détail des épisodes devient nécessaire) et par la resynchronisation
    quotidienne, qui passe `seulement_vivantes` pour ne relire que les saisons
    susceptibles d'avoir changé, et `detail`, la fiche TMDB qu'elle a déjà.

    Les saisons sont lues chez TMDB en parallèle, puis enregistrées d'un bloc
    dans un thread : la boucle n'attend jamais la base.
    """
    # lus dans le thread : après un commit, l'objet est expiré et y accéder
    # relancerait une requête, ici sur la boucle
    id_serie, reference = await en_thread(lambda: (serie.id_serie, serie.reference_tmdb))
    if detail is None:
        detail = await tmdb.get_serie(reference)
    if detail is None:
        return

    resumes = detail.get("seasons", [])
    if seulement_vivantes:
        resumes = await en_thread(_saisons_a_relire, db, id_serie, resumes)

    limite = asyncio.Semaphore(SAISONS_EN_PARALLELE)

    async def lire(resume: dict) -> dict | None:
        async with limite:
            return await tmdb.get_saison(reference, resume["season_number"])

    saisons = await asyncio.gather(*(lire(resume) for resume in resumes))
    await en_thread(_enregistrer_saisons, db, id_serie, list(zip(resumes, saisons)))


def _enregistrer_saisons(db: Session, id_serie: int,
                         saisons: list[tuple[dict, dict | None]]) -> None:
    """Upserte les saisons lues chez TMDB et leurs épisodes, puis valide."""
    for resume, donnees_saison in saisons:
        if donnees_saison is None:
            continue

        _reprendre_saison_recreee(db, id_serie, resume["season_number"], resume["id"])
        valeurs_saison = {
            "id_serie": id_serie,
            "reference_tmdb": resume["id"],
            "num_saison": resume["season_number"],
            "titre": donnees_saison.get("name"),
            "affiche": donnees_saison.get("poster_path"),
            "date_diffusion": _date_ou_none(donnees_saison.get("air_date")),
        }
        id_saison = db.scalar(insert(Saison).values(**valeurs_saison).on_conflict_do_update(
            index_elements=["reference_tmdb"], set_=valeurs_saison
        ).returning(Saison.id_saison))

        lignes = [{
            "id_saison": id_saison,
            "reference_tmdb": ep["id"],
            "num_episode": ep["episode_number"],
            "titre": ep.get("name"),
            "synopsis": ep.get("overview"),
            "duree": ep.get("runtime"),
            "date_diffusion": _date_ou_none(ep.get("air_date")),
            "vignette": ep.get("still_path"),
        } for ep in donnees_saison.get("episodes", [])]
        if lignes:
            _liberer_numeros(db, id_saison, lignes)
            requete = insert(Episode).values(lignes)
            db.execute(requete.on_conflict_do_update(
                index_elements=["reference_tmdb"],
                set_={colonne: requete.excluded[colonne] for colonne in (
                    "id_saison", "num_episode", "titre", "synopsis",
                    "duree", "date_diffusion", "vignette")},
            ))

    db.commit()
