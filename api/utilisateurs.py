# api/utilisateurs.py
from fastapi import (APIRouter, BackgroundTasks, Depends, HTTPException,
                     Request, status)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from api.dependances import client_tmdb, envoyeur_mail, utilisateur_courant
from core.concurrence import en_thread
from core.limitation import LIMITE_INSCRIPTION, exiger_quota_mail, limiteur
from core.securite import (creer_jeton_reset, creer_jeton_verification,
                           hacher_mot_de_passe)
from db.database import get_db
from models import (Abonnement, Blocage, Film, Notification, Serie, SuivreFilm,
                       SuivreSerie, Utilisateur, VisionnerFilm)
from schemas.profil import Epingles, EpinglesMaj, TypeTitre
from schemas.recherche import ResultatRecherche
from schemas.social import (AvisProfil, Compatibilite, ProfilPublic,
                               RecommandationCreation, ResumeUtilisateur)
from schemas.utilisateur import (UtilisateurCreation, UtilisateurMaj,
                                     UtilisateurPublic)
from services import (catalogue_service, moderation_service, notification_service,
                      profil_service, social_service)
from services.apple_auth import revoquer as revoquer_apple
from services.tmdb_client import ClientTMDB
from services.email_service import (Envoyeur, envoyer_mail_compte_existant,
                                    envoyer_mail_verification)

router = APIRouter()


# Une recommandation fait sonner le téléphone du destinataire. On exige donc un
# lien social, et on plafonne les envois vers une même personne sur la journée :
# suivre quelqu'un étant libre, le lien seul ne protégerait de rien.
RECOMMANDATIONS_PAR_JOUR = 3

MESSAGE_INSCRIPTION = ("Regarde tes mails, on t'a envoyé un lien "
                       "pour finir ton inscription.")


@router.post("", status_code=status.HTTP_202_ACCEPTED)
@limiteur.limit(LIMITE_INSCRIPTION)  # anti création massive de comptes
def inscrire(
    request: Request,
    donnees: UtilisateurCreation,
    taches: BackgroundTasks,
    db: Session = Depends(get_db),
    envoyeur: Envoyeur = Depends(envoyeur_mail),
):
    """Inscription. La réponse est **identique** que l'adresse existe déjà ou non
    (anti-énumération) : c'est le mail reçu qui diffère. Seul le pseudo, non
    sensible et imposé à l'utilisateur, peut renvoyer un conflit explicite."""
    if db.scalar(select(Utilisateur).where(Utilisateur.pseudo == donnees.pseudo)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce pseudo est déjà pris.")

    # chaque inscription envoie un mail (confirmation, ou « compte existant » au
    # propriétaire) : sans quota par adresse, on inonderait la boîte d'autrui
    exiger_quota_mail(donnees.adresse_mail)

    existant = db.scalar(select(Utilisateur).where(
        Utilisateur.adresse_mail == donnees.adresse_mail))
    if existant is not None:
        # On ne crée rien et on ne le dit pas : on prévient le vrai propriétaire.
        # (compte Google, sans mot de passe : rien à réinitialiser → pas de mail)
        if existant.mot_de_passe is not None:
            jeton_reset = creer_jeton_reset(existant.id_utilisateur, existant.mot_de_passe)
            taches.add_task(envoyer_mail_compte_existant, envoyeur,
                            existant.adresse_mail, existant.pseudo, jeton_reset)
        return {"message": MESSAGE_INSCRIPTION}

    utilisateur = Utilisateur(
        adresse_mail=donnees.adresse_mail,
        pseudo=donnees.pseudo,
        mot_de_passe=hacher_mot_de_passe(donnees.mot_de_passe),
    )
    db.add(utilisateur)
    db.commit()
    db.refresh(utilisateur)

    # compte créé non vérifié : on envoie le lien de confirmation hors du chemin critique
    jeton = creer_jeton_verification(utilisateur.id_utilisateur)
    taches.add_task(envoyer_mail_verification, envoyeur,
                    utilisateur.adresse_mail, utilisateur.pseudo, jeton)
    return {"message": MESSAGE_INSCRIPTION}


# déclaré avant /{id_utilisateur}, sinon "moi" serait capté comme un id
@router.get("/moi", response_model=UtilisateurPublic)
def moi(utilisateur: Utilisateur = Depends(utilisateur_courant)):
    return utilisateur


@router.patch("/moi", response_model=UtilisateurPublic)
def modifier_moi(
    donnees: UtilisateurMaj,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Met à jour le profil (pseudo, avatar, partage) — champs absents inchangés."""
    champs = donnees.model_dump(exclude_unset=True)
    for obligatoire in ("pseudo", "profil_partage"):
        if champs.get(obligatoire) is None:
            champs.pop(obligatoire, None)  # null ignoré
    nouveau_pseudo = champs.get("pseudo")
    if (nouveau_pseudo and nouveau_pseudo != utilisateur.pseudo
            and db.scalar(select(Utilisateur).where(Utilisateur.pseudo == nouveau_pseudo))):
        raise HTTPException(status.HTTP_409_CONFLICT, "Ce pseudo est déjà pris.")
    for champ, valeur in champs.items():
        setattr(utilisateur, champ, valeur)
    db.commit()
    db.refresh(utilisateur)
    return utilisateur


@router.delete("/moi", status_code=status.HTTP_204_NO_CONTENT)
def supprimer_moi(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Supprime définitivement le compte : suivis, visionnages, avis, abonnements,
    appareils et notifications partent en cascade.

    Exigé par l'App Store (5.1.1 v) dès lors que l'app crée des comptes — et il
    s'agit d'une vraie suppression, pas d'une désactivation.
    """
    if utilisateur.jeton_revocation_apple:
        # Apple demande de révoquer l'accès avant d'oublier le compte
        revoquer_apple(utilisateur.jeton_revocation_apple)
    db.delete(utilisateur)
    db.commit()


# déclarés avant /{id_utilisateur} (deux segments : pas de collision, mais on groupe le "moi")
@router.get("/moi/favoris", response_model=list[ResultatRecherche])
def mes_favoris(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Séries et films marqués favoris — carrousel du profil."""
    uid = utilisateur.id_utilisateur
    series = db.scalars(
        select(Serie).join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
        .where(SuivreSerie.id_utilisateur == uid, SuivreSerie.favori.is_(True))
        .order_by(SuivreSerie.date_ajout.desc())).all()
    films = db.scalars(
        select(Film).join(SuivreFilm, SuivreFilm.id_film == Film.id_film)
        .where(SuivreFilm.id_utilisateur == uid, SuivreFilm.favori.is_(True))).all()
    return ([ResultatRecherche.depuis_serie(s) for s in series]
            + [ResultatRecherche.depuis_film(f) for f in films])


@router.get("/moi/a-voir", response_model=list[ResultatRecherche])
def mes_a_voir(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Séries et films mis de côté pour plus tard — carrousel du profil.

    Les séries d'abord, les plus récemment ajoutées en tête ; puis les films.
    Sans les séries, une série mise « à voir » n'apparaissait dans aucune liste
    du profil.
    """
    series = db.scalars(
        select(Serie).join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
        .where(SuivreSerie.id_utilisateur == utilisateur.id_utilisateur,
               SuivreSerie.statut_suivi == "a_voir")
        .order_by(SuivreSerie.date_ajout.desc())).all()
    films = db.scalars(
        select(Film).join(SuivreFilm, SuivreFilm.id_film == Film.id_film)
        .where(SuivreFilm.id_utilisateur == utilisateur.id_utilisateur,
               SuivreFilm.statut == "a_voir")
        .order_by(Film.titre)).all()  # suivre_film n'horodate pas les ajouts
    return ([ResultatRecherche.depuis_serie(s) for s in series]
            + [ResultatRecherche.depuis_film(f) for f in films])


@router.get("/moi/films-vus", response_model=list[ResultatRecherche])
def mes_films_vus(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Films vus récemment (distincts, dernier visionnage d'abord) — carrousel du profil."""
    uid = utilisateur.id_utilisateur
    dernier = (
        select(VisionnerFilm.id_film,
               func.max(VisionnerFilm.date_visionnage).label("dernier"))
        .where(VisionnerFilm.id_utilisateur == uid)
        .group_by(VisionnerFilm.id_film).subquery())
    films = db.scalars(
        select(Film).join(dernier, Film.id_film == dernier.c.id_film)
        .order_by(dernier.c.dernier.desc()).limit(20)).all()
    return [ResultatRecherche.depuis_film(f) for f in films]


# ── Profil : titres épinglés ──

@router.put("/moi/epingles", response_model=Epingles)
def modifier_epingles(
    donnees: EpinglesMaj,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Remplace mes titres préférés (3 séries et 3 films au plus, dans l'ordre)."""
    uid = utilisateur.id_utilisateur
    if not profil_service.epingler(db, uid, donnees.series, donnees.films):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Titre introuvable.")
    return profil_service.epingles(db, uid)


@router.get("/moi/epinglables", response_model=list[ResultatRecherche])
def mes_epinglables(
    type: TypeTitre,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Ma bibliothèque, favoris d'abord : de quoi choisir mes préférés."""
    return profil_service.epinglables(db, utilisateur.id_utilisateur, type)


# ── Social : abonnements (suivre un utilisateur ; amitié = suivi mutuel) ──

def _utilisateur_actif_ou_404(db: Session, id_utilisateur: int) -> Utilisateur:
    cible = db.get(Utilisateur, id_utilisateur)
    if cible is None or cible.statut_compte != "actif":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profil introuvable.")
    return cible


def _visible_ou_404(db: Session, moi: Utilisateur, id_utilisateur: int) -> Utilisateur:
    """Comme ci-dessus, mais un blocage rend la personne introuvable.

    Le même 404 que pour un compte inexistant, volontairement : révéler
    « vous êtes bloqué » renseignerait la personne bloquée.
    """
    cible = _utilisateur_actif_ou_404(db, id_utilisateur)
    if moderation_service.bloque(db, moi.id_utilisateur, id_utilisateur):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profil introuvable.")
    return cible


# déclarée avant les routes /{id_utilisateur}/… : un pseudo « avis » ou
# « abonnes » serait sinon capté par elles
@router.get("/par-pseudo/{pseudo}", response_model=ProfilPublic)
def lire_par_pseudo(
    pseudo: str,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Le profil derrière un lien syncwatch.fr/u/{pseudo} ouvert dans l'app.

    Ne dépend pas du partage web : dans l'app, les membres se voient déjà.
    """
    cible = db.scalar(select(Utilisateur).where(Utilisateur.pseudo == pseudo))
    if cible is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profil introuvable.")
    cible = _visible_ou_404(db, utilisateur, cible.id_utilisateur)
    return social_service.profil_detaille(db, utilisateur.id_utilisateur, cible)


@router.post("/{id_utilisateur}/abonner", status_code=status.HTTP_201_CREATED)
def abonner(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """S'abonner à un utilisateur (asymétrique). Suivi mutuel = amis."""
    if id_utilisateur == utilisateur.id_utilisateur:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Tu ne peux pas te suivre toi-même.")
    _utilisateur_actif_ou_404(db, id_utilisateur)
    if moderation_service.j_ai_bloque(db, utilisateur.id_utilisateur, id_utilisateur):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Débloque cette personne pour la suivre.")
    if moderation_service.bloque(db, utilisateur.id_utilisateur, id_utilisateur):
        # bloqué par l'autre : même 404 qu'un compte inexistant, sinon le 403
        # confirmerait le blocage à qui n'est pas censé le savoir
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profil introuvable.")
    cle = {"id_suiveur": utilisateur.id_utilisateur, "id_suivi": id_utilisateur}
    if db.get(Abonnement, cle) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Tu suis déjà cette personne.")
    db.add(Abonnement(**cle))
    # Une seule notification par abonné : sans ce garde-fou, s'abonner et se
    # désabonner en boucle envoyait un push à chaque tour à la personne suivie.
    deja_notifie = db.scalar(select(Notification.id_notification).where(
        Notification.type == "abonnement",
        Notification.id_utilisateur == id_utilisateur,
        Notification.id_acteur == utilisateur.id_utilisateur).limit(1))
    if deja_notifie is not None:
        db.commit()
        return {"statut": "abonne"}
    # notif sociale : prévenir la personne suivie (+ push si elle a un appareil) ;
    # notifier valide l'abonnement avec la notification
    notification_service.notifier(
        db, id_utilisateur, "abonnement",
        f"{utilisateur.pseudo} a commencé à te suivre",
        id_acteur=utilisateur.id_utilisateur,
        donnees={"cible": "profil", "id_acteur": str(utilisateur.id_utilisateur)})
    return {"statut": "abonne"}


@router.delete("/{id_utilisateur}/abonner", status_code=status.HTTP_204_NO_CONTENT)
def se_desabonner(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    lien = db.get(Abonnement, {"id_suiveur": utilisateur.id_utilisateur,
                               "id_suivi": id_utilisateur})
    if lien is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tu ne suis pas cette personne.")
    db.delete(lien)
    db.commit()


@router.post("/{id_utilisateur}/bloquer", status_code=status.HTTP_201_CREATED)
def bloquer(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Bloque une personne : elle disparaît de votre vue, et vous de la sienne.

    Exigé par la directive 1.2 de l'App Store. Unilatéral et silencieux — la
    personne bloquée n'en est pas informée, c'est le principe.
    """
    if id_utilisateur == utilisateur.id_utilisateur:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Tu ne peux pas te bloquer toi-même.")
    _utilisateur_actif_ou_404(db, id_utilisateur)
    moderation_service.bloquer(db, utilisateur.id_utilisateur, id_utilisateur)
    return {"statut": "bloque"}


@router.delete("/{id_utilisateur}/bloquer", status_code=status.HTTP_204_NO_CONTENT)
def debloquer(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Retire le blocage. Les abonnements rompus ne sont pas rétablis."""
    moderation_service.debloquer(db, utilisateur.id_utilisateur, id_utilisateur)


@router.get("/moi/blocages", response_model=list[ResumeUtilisateur])
def mes_blocages(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les personnes que j'ai bloquées — sans quoi le blocage serait sans retour."""
    bloques = db.scalars(
        select(Utilisateur)
        .join(Blocage, Blocage.id_bloque == Utilisateur.id_utilisateur)
        .where(Blocage.id_bloqueur == utilisateur.id_utilisateur)
        .order_by(Utilisateur.pseudo)).all()
    return social_service.resumes(db, utilisateur.id_utilisateur, list(bloques))


@router.get("/{id_utilisateur}/abonnes", response_model=list[ResumeUtilisateur])
def abonnes(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les utilisateurs qui suivent {id_utilisateur}."""
    _visible_ou_404(db, utilisateur, id_utilisateur)
    users = db.scalars(
        select(Utilisateur)
        .join(Abonnement, Abonnement.id_suiveur == Utilisateur.id_utilisateur)
        .where(Abonnement.id_suivi == id_utilisateur,
               Utilisateur.id_utilisateur.not_in(
                   moderation_service.ids_masques(db, utilisateur.id_utilisateur)))
        .order_by(Abonnement.date_abonnement.desc())).all()
    return social_service.resumes(db, utilisateur.id_utilisateur, list(users))


@router.get("/{id_utilisateur}/abonnements", response_model=list[ResumeUtilisateur])
def abonnements(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les utilisateurs que {id_utilisateur} suit."""
    _visible_ou_404(db, utilisateur, id_utilisateur)
    users = db.scalars(
        select(Utilisateur)
        .join(Abonnement, Abonnement.id_suivi == Utilisateur.id_utilisateur)
        .where(Abonnement.id_suiveur == id_utilisateur,
               Utilisateur.id_utilisateur.not_in(
                   moderation_service.ids_masques(db, utilisateur.id_utilisateur)))
        .order_by(Abonnement.date_abonnement.desc())).all()
    return social_service.resumes(db, utilisateur.id_utilisateur, list(users))


@router.get("/{id_utilisateur}/series-suivies", response_model=list[ResultatRecherche])
def series_suivies(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Séries suivies par un utilisateur (carrousel du profil public)."""
    _visible_ou_404(db, utilisateur, id_utilisateur)
    series = db.scalars(
        select(Serie).join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
        .where(SuivreSerie.id_utilisateur == id_utilisateur)
        .order_by(SuivreSerie.date_ajout.desc()).limit(30)).all()
    return [ResultatRecherche.depuis_serie(s) for s in series]


@router.get("/{id_utilisateur}/films-vus", response_model=list[ResultatRecherche])
def films_vus_utilisateur(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Films vus par un utilisateur (carrousel du profil public).

    Son absence rendait le profil incohérent : la recherche annonçait « 2
    films », et la fiche n'offrait aucun moyen de les voir.
    """
    _visible_ou_404(db, utilisateur, id_utilisateur)
    dernier = (
        select(VisionnerFilm.id_film,
               func.max(VisionnerFilm.date_visionnage).label("dernier"))
        .where(VisionnerFilm.id_utilisateur == id_utilisateur)
        .group_by(VisionnerFilm.id_film).subquery())
    films = db.scalars(
        select(Film).join(dernier, Film.id_film == dernier.c.id_film)
        .order_by(dernier.c.dernier.desc()).limit(30)).all()
    return [ResultatRecherche.depuis_film(f) for f in films]


@router.get("/{id_utilisateur}/avis", response_model=list[AvisProfil])
def avis_utilisateur(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Derniers avis (titre + note) d'un utilisateur — section du profil public."""
    _visible_ou_404(db, utilisateur, id_utilisateur)
    return social_service.avis_profil(db, id_utilisateur)


@router.get("/{id_utilisateur}/en-commun", response_model=list[ResultatRecherche])
def en_commun(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les séries et les films que {id_utilisateur} et moi avons tous les deux."""
    _visible_ou_404(db, utilisateur, id_utilisateur)
    return social_service.titres_en_commun(db, utilisateur.id_utilisateur, id_utilisateur)


@router.get("/{id_utilisateur}/compatibilite", response_model=Compatibilite)
def compatibilite(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Compatibilité de goûts, pour l'app jusqu'à la 1.3 : à retirer avec elle.

    Un pourcentage tiré le plus souvent d'un seul titre ne disait rien. L'app
    montre désormais les titres en commun, voir ci-dessus.
    """
    _visible_ou_404(db, utilisateur, id_utilisateur)
    return social_service.compatibilite(db, utilisateur.id_utilisateur, id_utilisateur)


@router.post("/{id_utilisateur}/recommander", status_code=status.HTTP_201_CREATED)
async def recommander(
    id_utilisateur: int,
    donnees: RecommandationCreation,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
    tmdb: ClientTMDB = Depends(client_tmdb),
):
    """Recommande un titre à un utilisateur : notification (+ push) « X te recommande … ».

    Route async (elle attend TMDB) : le SQL et le push passent par en_thread.
    """
    # lus avant tout commit, qui expirerait l'objet
    id_auteur, pseudo = utilisateur.id_utilisateur, utilisateur.pseudo
    if id_utilisateur == id_auteur:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Tu ne peux pas te recommander un titre.")
    await en_thread(_verifier_recommandation, db, id_auteur, id_utilisateur)

    if donnees.type == "serie":
        serie = await catalogue_service.obtenir_serie(db, tmdb, donnees.reference_tmdb)
        if serie is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Série introuvable.")
        titre, id_serie, id_film = serie.titre, serie.id_serie, None
    else:
        film = await catalogue_service.obtenir_film(db, tmdb, donnees.reference_tmdb)
        if film is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Film introuvable.")
        titre, id_serie, id_film = film.titre, None, film.id_film

    await en_thread(
        notification_service.notifier,
        db, id_utilisateur, "recommandation",
        f"{pseudo} te recommande {titre}",
        id_acteur=id_auteur, id_serie=id_serie, id_film=id_film,
        donnees={"reference_tmdb": str(donnees.reference_tmdb), "cible": donnees.type})
    return {"statut": "recommande"}


def _verifier_recommandation(db: Session, id_auteur: int, id_destinataire: int) -> None:
    """Destinataire actif, suivi par l'auteur, et quota du jour non atteint."""
    _utilisateur_actif_ou_404(db, id_destinataire)

    if db.scalar(select(Abonnement.id_suivi).where(
            Abonnement.id_suiveur == id_auteur,
            Abonnement.id_suivi == id_destinataire)) is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Tu dois suivre cette personne pour lui recommander un titre.")

    envoyees_aujourdhui = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.id_utilisateur == id_destinataire,
            Notification.id_acteur == id_auteur,
            Notification.type == "recommandation",
            Notification.date_envoi >= func.current_date()))
    if envoyees_aujourdhui >= RECOMMANDATIONS_PAR_JOUR:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Tu lui as déjà recommandé assez de titres aujourd'hui.")


@router.get("/{id_utilisateur}", response_model=ProfilPublic)
def lire(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Profil public détaillé (compteurs + relation) — jamais l'adresse mail."""
    cible = _visible_ou_404(db, utilisateur, id_utilisateur)
    return social_service.profil_detaille(db, utilisateur.id_utilisateur, cible)
