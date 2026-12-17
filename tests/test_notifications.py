# tests/test_notifications.py
import logging
from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import func, select

from models import Appareil, Episode, Notification, Utilisateur
from services import notification_service
from tests.faux_tmdb import REF_SERIE


def _entete(jeton):
    return {"Authorization": f"Bearer {jeton}"}


class FauxPousseur:
    """Doublure du canal push. `perimes` = jetons que le service déclarerait morts."""

    def __init__(self, perimes=()):
        self.envois = []
        self.perimes = list(perimes)

    def envoyer(self, jetons, titre, corps, donnees=None, badge=None):
        self.envois.append((jetons, titre, corps, donnees, badge))
        return [j for j in jetons if j in self.perimes]


@pytest.fixture()
def diffusion_d_hier(client, jeton, db, hier):
    """Série suivie + appareil enregistré + un épisode diffusé hier (S02E02),
    à 10 h, heure de Paris : le scan doit le notifier."""
    client.post(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton))
    client.post("/appareils", headers=_entete(jeton),
                json={"jeton_notif": "fcm-jeton-1", "plateforme": "android"})
    episode = db.scalar(select(Episode).where(Episode.reference_tmdb == 2002))
    episode.date_diffusion = hier
    db.commit()
    return episode


def test_enregistrer_appareil(client, jeton):
    reponse = client.post("/appareils", headers=_entete(jeton),
                          json={"jeton_notif": "fcm-abc", "plateforme": "android"})
    assert reponse.status_code == 201
    assert reponse.json()["plateforme"] == "android"


def test_meme_jeton_reattribue(client, jeton, inscrire, db):
    client.post("/appareils", headers=_entete(jeton),
                json={"jeton_notif": "fcm-partage", "plateforme": "android"})

    inscrire(adresse_mail="autre@example.com", pseudo="autre")
    jeton2 = client.post("/auth/connexion", data={
        "username": "autre", "password": "motdepasse123"}).json()["access_token"]
    client.post("/appareils", headers=_entete(jeton2),
                json={"jeton_notif": "fcm-partage", "plateforme": "android"})

    # un seul appareil, rattaché au dernier compte connecté
    assert db.scalar(select(func.count()).select_from(Appareil)) == 1
    appareil = db.scalar(select(Appareil))
    assert appareil.utilisateur.pseudo == "autre"


def test_plateforme_invalide(client, jeton):
    reponse = client.post("/appareils", headers=_entete(jeton),
                          json={"jeton_notif": "x", "plateforme": "windows"})
    assert reponse.status_code == 422


def test_supprimer_appareil(client, jeton):
    id_appareil = client.post("/appareils", headers=_entete(jeton),
                              json={"jeton_notif": "fcm-abc",
                                    "plateforme": "ios"}).json()["id_appareil"]
    assert client.delete(f"/appareils/{id_appareil}",
                         headers=_entete(jeton)).status_code == 204
    assert client.delete(f"/appareils/{id_appareil}",
                         headers=_entete(jeton)).status_code == 404


def test_scan_cree_notification_et_pousse(client, jeton, db, diffusion_d_hier):
    pousseur = FauxPousseur()
    creees = notification_service.scanner_diffusions(db, pousseur)
    assert creees == 1

    jetons, _, corps, donnees, badge = pousseur.envois[0]
    assert jetons == ["fcm-jeton-1"]
    assert "Les Chroniques" in corps and "S02E02" in corps
    # payload de navigation : ouvre la fiche série au tap
    assert badge == 1  # pastille iOS = notifications non lues

    notifications = client.get("/notifications", headers=_entete(jeton)).json()
    assert len(notifications) == 1
    assert notifications[0]["type"] == "nouvel_episode"
    # au tap, l'app ouvre la fiche et marque lue la notification du push
    assert donnees == {"reference_tmdb": REF_SERIE, "cible": "serie",
                       "id_notification": notifications[0]["id_notification"]}
    assert notifications[0]["lue"] is False
    assert notifications[0]["id_episode"] == diffusion_d_hier.id_episode


def test_scan_idempotent(client, jeton, db, diffusion_d_hier):
    assert notification_service.scanner_diffusions(db) == 1
    assert notification_service.scanner_diffusions(db) == 0
    assert len(client.get("/notifications", headers=_entete(jeton)).json()) == 1


def test_scan_ignore_suivi_abandonne(client, jeton, db, diffusion_d_hier):
    client.patch(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                 json={"statut_suivi": "abandonnee"})
    assert notification_service.scanner_diffusions(db) == 0


def test_marquer_lue_et_filtrer(client, jeton, db, diffusion_d_hier):
    notification_service.scanner_diffusions(db)
    id_notification = client.get("/notifications",
                                 headers=_entete(jeton)).json()[0]["id_notification"]

    reponse = client.patch(f"/notifications/{id_notification}/lue", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["lue"] is True
    assert client.get("/notifications", params={"lue": False},
                      headers=_entete(jeton)).json() == []


def test_notification_porte_la_cible(client, jeton, db, diffusion_d_hier):
    # une notif d'épisode doit pointer vers la fiche série (reference_tmdb + cible)
    notification_service.scanner_diffusions(db)
    notif = client.get("/notifications", headers=_entete(jeton)).json()[0]
    assert notif["cible"] == "serie"
    assert notif["reference_tmdb"] == REF_SERIE


def test_notification_dautrui_introuvable(client, jeton, inscrire, db, diffusion_d_hier):
    notification_service.scanner_diffusions(db)
    id_notification = client.get("/notifications",
                                 headers=_entete(jeton)).json()[0]["id_notification"]

    inscrire(adresse_mail="autre@example.com", pseudo="autre")
    jeton2 = client.post("/auth/connexion", data={
        "username": "autre", "password": "motdepasse123"}).json()["access_token"]
    assert client.patch(f"/notifications/{id_notification}/lue",
                        headers=_entete(jeton2)).status_code == 404


def test_notifications_sans_jeton(client):
    assert client.get("/notifications").status_code == 401
    assert client.post("/appareils",
                       json={"jeton_notif": "x", "plateforme": "web"}).status_code == 401


def test_scan_retire_les_jetons_perimes(client, jeton, db, diffusion_d_hier):
    # FCM répond « jeton inconnu » (app désinstallée) : l'appareil doit disparaître
    pousseur = FauxPousseur(perimes=["fcm-jeton-1"])
    notification_service.scanner_diffusions(db, pousseur)
    assert db.scalar(select(func.count()).select_from(Appareil)) == 0


def test_scan_garde_les_jetons_valides(client, jeton, db, diffusion_d_hier):
    notification_service.scanner_diffusions(db, FauxPousseur())
    assert db.scalar(select(func.count()).select_from(Appareil)) == 1


def _creer_notifs(db, client, jeton, nombre):
    """N notifications système pour le compte courant, sans passer par le scan."""
    from models import Notification, Utilisateur
    from sqlalchemy import select as _select
    uid = db.scalar(_select(Utilisateur.id_utilisateur).where(
        Utilisateur.pseudo == "celian"))
    for i in range(nombre):
        db.add(Notification(id_utilisateur=uid, type="systeme", contenu=f"message {i}"))
    db.commit()


def test_liste_bornee_par_defaut(client, jeton, db):
    _creer_notifs(db, client, jeton, 60)
    assert len(client.get("/notifications", headers=_entete(jeton)).json()) == 50


def test_limite_ajustable_et_plafonnee(client, jeton, db):
    _creer_notifs(db, client, jeton, 60)
    assert len(client.get("/notifications", headers=_entete(jeton),
                          params={"limite": 10}).json()) == 10
    # au-delà du plafond, la requête est refusée plutôt que servie
    assert client.get("/notifications", headers=_entete(jeton),
                      params={"limite": 500}).status_code == 422


def test_compteur_non_lues_ignore_la_limite(client, jeton, db):
    """La pastille doit rester juste au-delà de la limite de la liste."""
    _creer_notifs(db, client, jeton, 60)
    reponse = client.get("/notifications/nombre-non-lues", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["nombre"] == 60


def test_compteur_suit_les_lectures(client, jeton, db, diffusion_d_hier):
    notification_service.scanner_diffusions(db)
    notifs = client.get("/notifications", headers=_entete(jeton)).json()
    client.patch(f"/notifications/{notifs[0]['id_notification']}/lue",
                 headers=_entete(jeton))
    assert client.get("/notifications/nombre-non-lues",
                      headers=_entete(jeton)).json()["nombre"] == 0


def test_cible_resolue_pour_toute_la_liste(client, jeton, db, diffusion_d_hier):
    """La résolution par lot doit donner le même résultat que l'ancienne, une par une."""
    notification_service.scanner_diffusions(db)
    _creer_notifs(db, client, jeton, 3)  # notifications sans cible, mélangées
    notifs = client.get("/notifications", headers=_entete(jeton)).json()

    avec_cible = [n for n in notifs if n["reference_tmdb"] is not None]
    assert len(avec_cible) == 1
    assert avec_cible[0]["cible"] == "serie"
    assert all(n["cible"] is None for n in notifs if n["reference_tmdb"] is None)


# --- Séries terminées : une nouvelle saison doit les réveiller ---

def _statut(client, jeton, statut):
    client.patch(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                 json={"statut_suivi": statut})


def test_serie_terminee_notifiee_et_remise_en_cours(client, jeton, db,
                                                    diffusion_d_hier):
    """Une série finie ne l'est plus quand un épisode sort : sans ça, l'utilisateur
    n'apprenait jamais l'arrivée d'une nouvelle saison."""
    _statut(client, jeton, "terminee")

    assert notification_service.scanner_diffusions(db) == 1

    notifs = client.get("/notifications", headers=_entete(jeton)).json()
    assert any(n["type"] == "nouvel_episode" for n in notifs)

    from models import Serie, SuivreSerie
    statut = db.scalar(
        select(SuivreSerie.statut_suivi)
        .join(Serie, Serie.id_serie == SuivreSerie.id_serie)
        .where(Serie.reference_tmdb == REF_SERIE))
    assert statut == "en_cours"


def test_serie_terminee_remonte_dans_l_accueil_apres_notification(
        client, jeton, db, diffusion_d_hier):
    """La notification doit mener quelque part : « terminée » est exclu de l'accueil."""
    _statut(client, jeton, "terminee")
    assert client.get("/accueil", headers=_entete(jeton)).json() == []

    notification_service.scanner_diffusions(db)

    assert len(client.get("/accueil", headers=_entete(jeton)).json()) == 1


def test_serie_abandonnee_reste_silencieuse(client, jeton, db, diffusion_d_hier):
    """Un abandon est explicite : on ne revient pas dessus."""
    _statut(client, jeton, "abandonnee")
    assert notification_service.scanner_diffusions(db) == 0


def test_serie_en_pause_nest_pas_notifiee(client, jeton, db, diffusion_d_hier):
    """Une mise en pause est un retrait volontaire, qu'on respecte."""
    _statut(client, jeton, "en_pause")
    assert notification_service.scanner_diffusions(db) == 0


def test_sans_appareil_la_notification_existe_quand_meme(client, db, jeton, inscrire, caplog):
    """Un push impossible ne doit pas empêcher la notification, ni rester muet.

    Le cas s'était produit en production : un abonnement renvoyait 201 et plus
    rien n'apparaissait dans les logs — impossible de savoir si le push était
    parti, alors que la table `appareil` était simplement vide.
    """
    import logging

    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    id_bob = db.scalar(select(Utilisateur.id_utilisateur).where(
        Utilisateur.pseudo == "bob"))

    with caplog.at_level(logging.INFO):
        reponse = client.post(f"/utilisateurs/{id_bob}/abonner",
                              headers=_entete(jeton))

    assert reponse.status_code == 201
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.id_utilisateur == id_bob)) == 1
    assert "aucun appareil enregistré" in caplog.text


# --- quand notifier : le lendemain, en journée, avec rattrapage -------------

def _episode_date(db, date_diffusion):
    episode = db.scalar(select(Episode).where(Episode.reference_tmdb == 2002))
    episode.date_diffusion = date_diffusion
    db.commit()
    return episode


def test_episode_du_jour_attend_le_lendemain(client, jeton, db, diffusion_d_hier, hier):
    """Régression (17/12/2026) : TMDB donne la date américaine. Un épisode diffusé
    le 15 à 23 h à New York (5 h le 16 à Paris) était notifié le 15, avant de
    sortir. Le jour de sa date TMDB, il n'est pas encore notifié ; le lendemain, si."""
    _episode_date(db, hier + timedelta(days=1))
    assert notification_service.scanner_diffusions(db) == 0

    _episode_date(db, hier)
    assert notification_service.scanner_diffusions(db) == 1


def test_pas_de_push_la_nuit(client, jeton, db, diffusion_d_hier, hier, monkeypatch):
    """Régression (17/12/2026) : Neon raisonne en UTC, et le premier passage d'une
    nouvelle date UTC tombait à 2 h, heure de Paris : en prod, des push partaient
    à 02:03. La nuit, le scan n'envoie rien ; le matin, il envoie."""
    # S02E01 est dû (diffusé hier) ; S02E02 est daté d'aujourd'hui, ce que
    # l'ancien scan poussait dès 2 h
    db.scalar(select(Episode).where(Episode.reference_tmdb == 2001)).date_diffusion = hier
    _episode_date(db, hier + timedelta(days=1))
    pousseur = FauxPousseur()
    for heure in (0, 2, 8, 22, 23):
        nuit = datetime.combine(hier + timedelta(days=1), time(heure),
                                notification_service.FUSEAU_UTILISATEURS)
        monkeypatch.setattr(notification_service, "_maintenant", lambda: nuit)
        assert notification_service.scanner_diffusions(db, pousseur) == 0, heure
    assert pousseur.envois == []

    matin = datetime.combine(hier + timedelta(days=1), time(9),
                             notification_service.FUSEAU_UTILISATEURS)
    monkeypatch.setattr(notification_service, "_maintenant", lambda: matin)
    assert notification_service.scanner_diffusions(db, pousseur) == 1
    assert len(pousseur.envois) == 1


def test_rattrapage_d_une_journee_ratee(client, jeton, db, diffusion_d_hier, hier):
    """Régression (17/12/2026) : le scan ne regardait que le jour même ; en prod,
    8 épisodes diffusés pendant une panne du scan n'ont jamais été notifiés.
    Un épisode d'avant-hier est rattrapé ; un plus ancien ne l'est plus."""
    _episode_date(db, hier - timedelta(days=2))
    assert notification_service.scanner_diffusions(db) == 0

    _episode_date(db, hier - timedelta(days=1))
    assert notification_service.scanner_diffusions(db) == 1


# --- une panne FCM au milieu du lot -------------------------------------------

class PousseurEnPanne(FauxPousseur):
    """FCM tombe sur le premier envoi (réseau, quota…), puis répond normalement."""

    def envoyer(self, jetons, *args, **kwargs):
        super().envoyer(jetons, *args, **kwargs)
        if len(self.envois) == 1:
            raise RuntimeError("FCM indisponible")
        return []


def test_une_panne_fcm_ne_renvoie_pas_le_push(client, jeton, inscrire, db,
                                             diffusion_d_hier, hier, caplog):
    """Régression (17/12/2026) : le push partait avant l'enregistrement du lot.
    Une erreur FCM annulait tout : les notifications déjà poussées étaient
    renvoyées au passage suivant, toutes les 2 h, et les abonnés suivants ne
    recevaient rien."""
    inscrire(adresse_mail="bob@example.com", pseudo="bob")
    jeton_bob = client.post("/auth/connexion", data={
        "username": "bob", "password": "motdepasse123"}).json()["access_token"]
    client.post(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton_bob))
    client.post("/appareils", headers=_entete(jeton_bob),
                json={"jeton_notif": "fcm-bob", "plateforme": "ios"})
    _episode_date(db, hier)  # le suivi de bob a resynchronisé l'épisode

    pousseur = PousseurEnPanne()
    assert notification_service.scanner_diffusions(db, pousseur) == 2
    # le premier push a échoué, le second est parti quand même
    assert [envoi[0] for envoi in pousseur.envois] == [["fcm-jeton-1"], ["fcm-bob"]]
    assert db.scalar(select(func.count()).select_from(Notification)) == 2
    # la panne est signalée (Sentry), pas avalée
    assert any(r.levelno == logging.ERROR and "Push impossible" in r.getMessage()
               for r in caplog.records)

    # passage suivant : rien n'est renvoyé
    rejeu = FauxPousseur()
    assert notification_service.scanner_diffusions(db, rejeu) == 0
    assert rejeu.envois == []


def test_une_panne_fcm_ne_fait_pas_echouer_un_abonnement(client, jeton, inscrire, db,
                                                        monkeypatch):
    """Même cause que ci-dessus, côté notifications sociales : une erreur FCM
    remontait jusqu'à la route. L'app recevait une 500 alors que l'abonnement
    était déjà enregistré."""
    inscrire(adresse_mail="bob@example.com", pseudo="bob")
    jeton_bob = client.post("/auth/connexion", data={
        "username": "bob", "password": "motdepasse123"}).json()["access_token"]
    client.post("/appareils", headers=_entete(jeton_bob),
                json={"jeton_notif": "fcm-bob", "plateforme": "ios"})
    bob = db.scalar(select(Utilisateur).where(Utilisateur.pseudo == "bob"))
    monkeypatch.setattr(notification_service, "pousseur_par_defaut", PousseurEnPanne)

    reponse = client.post(f"/utilisateurs/{bob.id_utilisateur}/abonner",
                          headers=_entete(jeton))

    assert reponse.status_code < 300
    assert len(client.get("/notifications", headers=_entete(jeton_bob)).json()) == 1


def test_tout_marquer_lu_en_une_requete(client, jeton, db, inscrire):
    moi = client.get("/utilisateurs/moi", headers=_entete(jeton)).json()["id_utilisateur"]
    inscrire(adresse_mail="autre@example.com", pseudo="autre")
    autre = db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == "autre"))
    for destinataire in (moi, moi, autre):
        db.add(Notification(id_utilisateur=destinataire, type="systeme", contenu="x"))
    db.commit()

    assert client.post("/notifications/lues", headers=_entete(jeton)).status_code == 204
    assert client.get("/notifications/nombre-non-lues",
                      headers=_entete(jeton)).json() == {"nombre": 0}
    # celles des autres ne bougent pas
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.id_utilisateur == autre, Notification.lue.is_(False))) == 1


def test_tout_marquer_lu_demande_une_authentification(client):
    assert client.post("/notifications/lues").status_code == 401


def test_tout_marquer_lu_epargne_les_notifications_arrivees_depuis(client, jeton, db):
    moi = client.get("/utilisateurs/moi", headers=_entete(jeton)).json()["id_utilisateur"]
    vue = Notification(id_utilisateur=moi, type="systeme", contenu="affichée")
    db.add(vue)
    db.commit()
    db.add(Notification(id_utilisateur=moi, type="systeme", contenu="arrivée depuis"))
    db.commit()

    client.post("/notifications/lues", params={"jusqua": vue.id_notification},
                headers=_entete(jeton))
    non_lues = client.get("/notifications", params={"lue": False},
                          headers=_entete(jeton)).json()
    assert [n["contenu"] for n in non_lues] == ["arrivée depuis"]
