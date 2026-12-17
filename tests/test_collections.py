# tests/test_collections.py — listes de séries et de films des utilisateurs.
import pytest
from sqlalchemy import event, select

from models import Collection, LikeCollection, Notification, Utilisateur
from services import collection_service, notification_service
from tests.faux_tmdb import REF_FILM, REF_SERIE


def _h(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def _id(db, pseudo):
    return db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == pseudo))


def _jeton_de(client, pseudo, mdp="motdepasse123"):
    return client.post("/auth/connexion",
                       data={"username": pseudo, "password": mdp}).json()["access_token"]


@pytest.fixture()
def bob(client, db, inscrire):
    """Un second compte : (id, jeton)."""
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    return _id(db, "bob"), _jeton_de(client, "bob")


@pytest.fixture()
def en_cache(client, jeton):
    """La série et le film de test ouverts une fois : ils sont dans le cache,
    comme quand l'utilisateur ajoute un titre depuis sa fiche."""
    assert client.get(f"/series/{REF_SERIE}", headers=_h(jeton)).status_code == 200
    assert client.get(f"/films/{REF_FILM}", headers=_h(jeton)).status_code == 200


def _creer(client, jeton, **champs):
    reponse = client.post("/collections", headers=_h(jeton),
                          json={"nom": "Mes séries de Noël", **champs})
    assert reponse.status_code == 201, reponse.text
    return reponse.json()


def _ajouter(client, jeton, id_collection, type_="serie", reference=REF_SERIE):
    return client.post(f"/collections/{id_collection}/elements", headers=_h(jeton),
                       json={"type": type_, "reference_tmdb": reference})


def _publique(client, jeton, en_cache=None, **champs):
    """Une collection publique non vide de `jeton`."""
    collection = _creer(client, jeton, est_publique=True, **champs)
    assert _ajouter(client, jeton, collection["id_collection"]).status_code == 201
    return collection["id_collection"]


# --- création et contenu -------------------------------------------------------

class TestCreation:
    def test_privee_par_defaut(self, client, jeton):
        collection = _creer(client, jeton, description="  Pour les vacances  ")
        assert collection["est_publique"] is False
        assert collection["description"] == "Pour les vacances"
        assert collection["auteur"]["pseudo"] == "celian"
        assert collection["elements"] == [] and collection["nombre_elements"] == 0

    def test_nom_obligatoire(self, client, jeton):
        assert client.post("/collections", headers=_h(jeton),
                           json={"nom": "   "}).status_code == 422

    def test_propos_interdits_refuses(self, client, jeton):
        """Même filtre que les avis (App Store 1.2), sur le nom et la description."""
        for champs in ({"nom": "quel connard"},
                       {"nom": "Ok", "description": "pour le connard du bureau"}):
            assert client.post("/collections", headers=_h(jeton),
                               json=champs).status_code == 422
        id_collection = _creer(client, jeton)["id_collection"]
        assert client.patch(f"/collections/{id_collection}", headers=_h(jeton),
                            json={"nom": "connard"}).status_code == 422

    def test_nombre_de_collections_borne(self, client, jeton, monkeypatch):
        monkeypatch.setattr(collection_service, "MAX_COLLECTIONS", 2)
        _creer(client, jeton)
        _creer(client, jeton)
        assert client.post("/collections", headers=_h(jeton),
                           json={"nom": "une de trop"}).status_code == 409


class TestContenu:
    def test_series_et_films_melanges_dans_l_ordre(self, client, jeton, en_cache):
        id_collection = _creer(client, jeton)["id_collection"]
        assert _ajouter(client, jeton, id_collection).status_code == 201
        detail = _ajouter(client, jeton, id_collection, "film", REF_FILM).json()

        assert [(e["type"], e["reference_tmdb"]) for e in detail["elements"]] == [
            ("serie", REF_SERIE), ("film", REF_FILM)]
        assert [e["position"] for e in detail["elements"]] == [1, 2]
        assert detail["nombre_elements"] == 2
        # mosaïque : les affiches dans l'ordre des titres
        assert detail["affiches"] == ["/affiche.jpg", "/film.jpg"]
        # « Drame » est commun à la série et au film : il passe en tête
        assert detail["genres"] == ["Drame", "Science-Fiction & Fantastique"]

    def test_le_collage_est_borne(self, client, jeton, en_cache, monkeypatch):
        monkeypatch.setattr(collection_service, "NB_AFFICHES", 1)
        id_c = _creer(client, jeton)["id_collection"]
        _ajouter(client, jeton, id_c)
        _ajouter(client, jeton, id_c, "film", REF_FILM)
        detail = client.get(f"/collections/{id_c}", headers=_h(jeton)).json()
        assert len(detail["elements"]) == 2
        assert detail["affiches"] == ["/affiche.jpg"]

    def test_pas_de_doublon(self, client, jeton, en_cache):
        id_collection = _creer(client, jeton)["id_collection"]
        assert _ajouter(client, jeton, id_collection).status_code == 201
        assert _ajouter(client, jeton, id_collection).status_code == 409
        # la même référence TMDB en film est un autre titre
        assert _ajouter(client, jeton, id_collection, "film", REF_SERIE).status_code == 404

    def test_titre_absent_du_cache(self, client, jeton):
        id_collection = _creer(client, jeton)["id_collection"]
        assert _ajouter(client, jeton, id_collection).status_code == 404

    def test_nombre_de_titres_borne(self, client, jeton, en_cache, monkeypatch):
        monkeypatch.setattr(collection_service, "MAX_ELEMENTS", 1)
        id_collection = _creer(client, jeton)["id_collection"]
        assert _ajouter(client, jeton, id_collection).status_code == 201
        assert _ajouter(client, jeton, id_collection, "film", REF_FILM).status_code == 409

    def test_retirer_et_reordonner(self, client, jeton, en_cache):
        id_collection = _creer(client, jeton)["id_collection"]
        _ajouter(client, jeton, id_collection)
        elements = _ajouter(client, jeton, id_collection, "film", REF_FILM).json()["elements"]
        serie, film = (e["id_element"] for e in elements)

        detail = client.put(f"/collections/{id_collection}/ordre", headers=_h(jeton),
                            json={"ids_elements": [film, serie]}).json()
        assert [e["type"] for e in detail["elements"]] == ["film", "serie"]
        # un ordre incomplet laisserait des positions en double
        assert client.put(f"/collections/{id_collection}/ordre", headers=_h(jeton),
                          json={"ids_elements": [film]}).status_code == 422

        assert client.delete(f"/collections/{id_collection}/elements/{film}",
                             headers=_h(jeton)).status_code == 204
        detail = client.get(f"/collections/{id_collection}", headers=_h(jeton)).json()
        assert [e["type"] for e in detail["elements"]] == ["serie"]
        assert client.delete(f"/collections/{id_collection}/elements/{film}",
                             headers=_h(jeton)).status_code == 404

    def test_mes_collections_disent_si_elles_contiennent_le_titre(
            self, client, jeton, en_cache):
        """La fenêtre « Ajouter à une collection » d'une fiche."""
        avec = _creer(client, jeton, nom="Avec")["id_collection"]
        _creer(client, jeton, nom="Sans")
        _ajouter(client, jeton, avec)

        cartes = client.get(f"/collections/moi?type=serie&reference_tmdb={REF_SERIE}",
                            headers=_h(jeton)).json()
        assert {c["nom"]: c["contient"] for c in cartes} == {"Avec": True, "Sans": False}
        # sans titre demandé, la question ne se pose pas
        assert all(c["contient"] is None
                   for c in client.get("/collections/moi", headers=_h(jeton)).json())
        assert client.get("/collections/moi?type=serie",
                          headers=_h(jeton)).status_code == 422

    def test_la_derniere_modifiee_remonte(self, client, jeton, en_cache):
        ancienne = _creer(client, jeton, nom="Ancienne")["id_collection"]
        _creer(client, jeton, nom="Récente")
        _ajouter(client, jeton, ancienne)
        assert client.get("/collections/moi", headers=_h(jeton)).json()[0]["nom"] == "Ancienne"


# --- visibilité ------------------------------------------------------------------

class TestVisibilite:
    def test_une_collection_privee_est_invisible_aux_autres(self, client, jeton, bob):
        id_bob, jeton_bob = bob
        id_collection = _creer(client, jeton)["id_collection"]
        id_moi = _id_de(client, jeton)

        assert client.get(f"/collections/{id_collection}",
                          headers=_h(jeton_bob)).status_code == 404
        assert client.get(f"/utilisateurs/{id_moi}/collections",
                          headers=_h(jeton_bob)).json() == []
        # mais je vois toutes les miennes
        assert len(client.get(f"/utilisateurs/{id_moi}/collections",
                              headers=_h(jeton)).json()) == 1

        client.patch(f"/collections/{id_collection}", headers=_h(jeton),
                     json={"est_publique": True})
        assert client.get(f"/collections/{id_collection}",
                          headers=_h(jeton_bob)).status_code == 200

    def test_on_ne_modifie_pas_la_collection_d_un_autre(self, client, jeton, bob, en_cache):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        for reponse in (
            client.patch(f"/collections/{id_collection}", headers=_h(jeton_bob),
                         json={"nom": "volée"}),
            _ajouter(client, jeton_bob, id_collection, "film", REF_FILM),
            client.put(f"/collections/{id_collection}/ordre", headers=_h(jeton_bob),
                       json={"ids_elements": []}),
            client.delete(f"/collections/{id_collection}", headers=_h(jeton_bob)),
        ):
            assert reponse.status_code == 404

    def test_le_blocage_masque_dans_les_deux_sens(self, client, db, jeton, bob, en_cache):
        id_bob, jeton_bob = bob
        la_mienne = _publique(client, jeton)
        la_sienne = _publique(client, jeton_bob)
        client.post(f"/utilisateurs/{id_bob}/bloquer", headers=_h(jeton))

        assert client.get(f"/collections/{la_sienne}", headers=_h(jeton)).status_code == 404
        assert client.get(f"/collections/{la_mienne}",
                          headers=_h(jeton_bob)).status_code == 404
        assert client.get(f"/utilisateurs/{id_bob}/collections",
                          headers=_h(jeton)).json() == []
        assert client.get("/collections/populaires", headers=_h(jeton_bob)).json() == []

    def test_un_auteur_suspendu_disparait(self, client, db, jeton, bob, en_cache):
        id_bob, jeton_bob = bob
        la_sienne = _publique(client, jeton_bob)
        db.get(Utilisateur, id_bob).statut_compte = "suspendu"
        db.commit()
        assert client.get(f"/collections/{la_sienne}", headers=_h(jeton)).status_code == 404


def _id_de(client, jeton):
    return client.get("/utilisateurs/moi", headers=_h(jeton)).json()["id_utilisateur"]


# --- likes -----------------------------------------------------------------------

class TestLikes:
    def test_liker_une_fois_et_retirer(self, client, jeton, bob, en_cache):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        for _ in range(2):  # idempotent
            assert client.post(f"/collections/{id_collection}/like",
                               headers=_h(jeton_bob)).status_code == 204
        vue_de_bob = client.get(f"/collections/{id_collection}", headers=_h(jeton_bob)).json()
        assert (vue_de_bob["nombre_likes"], vue_de_bob["je_like"]) == (1, True)
        vue_de_moi = client.get(f"/collections/{id_collection}", headers=_h(jeton)).json()
        assert (vue_de_moi["nombre_likes"], vue_de_moi["je_like"]) == (1, False)

        client.delete(f"/collections/{id_collection}/like", headers=_h(jeton_bob))
        assert client.get(f"/collections/{id_collection}",
                          headers=_h(jeton)).json()["nombre_likes"] == 0

    def test_pas_de_like_sur_la_sienne_ni_sur_une_privee(self, client, jeton, bob):
        _, jeton_bob = bob
        la_mienne = _creer(client, jeton)["id_collection"]
        assert client.post(f"/collections/{la_mienne}/like",
                           headers=_h(jeton)).status_code == 400
        assert client.post(f"/collections/{la_mienne}/like",
                           headers=_h(jeton_bob)).status_code == 404

    def test_populaires_par_likes(self, client, db, jeton, bob, inscrire, en_cache):
        id_bob, jeton_bob = bob
        inscrire(pseudo="chloe", adresse_mail="chloe@example.com")
        jeton_chloe = _jeton_de(client, "chloe")
        peu = _publique(client, jeton_bob, nom="Peu likée")
        beaucoup = _publique(client, jeton_bob, nom="Très likée")
        _creer(client, jeton_bob, nom="Vide", est_publique=True)  # vide : exclue
        _creer(client, jeton_bob, nom="Privée")                  # privée : exclue
        for j in (jeton, jeton_chloe):
            client.post(f"/collections/{beaucoup}/like", headers=_h(j))
        client.post(f"/collections/{peu}/like", headers=_h(jeton))

        noms = [c["nom"] for c in client.get("/collections/populaires",
                                             headers=_h(jeton)).json()]
        assert noms == ["Très likée", "Peu likée"]
        # ses propres collections n'y figurent pas
        assert client.get("/collections/populaires", headers=_h(jeton_bob)).json() == []


class _Pousseur:
    def __init__(self):
        self.envois = []

    def envoyer(self, jetons, titre, corps, donnees=None, badge=None):
        self.envois.append((corps, donnees))
        return []


@pytest.fixture()
def pousseur(monkeypatch):
    """Capture les push des notifications sociales."""
    faux = _Pousseur()
    monkeypatch.setattr(notification_service, "pousseur_par_defaut", lambda: faux)
    return faux


class TestLikeNotifie:
    def test_l_auteur_est_prevenu_et_le_push_ouvre_la_collection(
            self, client, jeton, bob, en_cache, pousseur):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton, nom="Noël")
        client.post("/appareils", headers=_h(jeton),
                    json={"jeton_notif": "fcm-auteur", "plateforme": "ios"})

        client.post(f"/collections/{id_collection}/like", headers=_h(jeton_bob))

        notifs = client.get("/notifications", headers=_h(jeton)).json()
        assert [(n["type"], n["contenu"], n["id_collection"]) for n in notifs] == [
            ("like_collection", "bob a aimé ta collection « Noël »", id_collection)]
        corps, donnees = pousseur.envois[0]
        assert donnees["cible"] == "collection"
        assert donnees["id_collection"] == str(id_collection)
        assert donnees["id_notification"] == notifs[0]["id_notification"]

    def test_un_seul_avis_par_personne_et_par_collection(
            self, client, db, jeton, bob, en_cache, pousseur):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        url = f"/collections/{id_collection}/like"
        client.post(url, headers=_h(jeton_bob))
        client.post(url, headers=_h(jeton_bob))        # idempotent
        client.delete(url, headers=_h(jeton_bob))
        assert client.post(url, headers=_h(jeton_bob)).status_code == 204  # re-like
        assert db.scalar(select(LikeCollection)) is not None
        assert len(db.scalars(select(Notification)).all()) == 1

    def test_supprimer_la_collection_emporte_la_notification(
            self, client, db, jeton, bob, en_cache, pousseur):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        client.post(f"/collections/{id_collection}/like", headers=_h(jeton_bob))
        client.delete(f"/collections/{id_collection}", headers=_h(jeton))
        db.expire_all()
        assert db.scalar(select(Notification)) is None


class TestAimees:
    def test_mes_collections_aimees_le_dernier_like_d_abord(
            self, client, jeton, bob, en_cache, pousseur):
        _, jeton_bob = bob
        premiere = _publique(client, jeton, nom="Première")
        seconde = _publique(client, jeton, nom="Seconde")
        _publique(client, jeton, nom="Pas aimée")
        client.post(f"/collections/{premiere}/like", headers=_h(jeton_bob))
        client.post(f"/collections/{seconde}/like", headers=_h(jeton_bob))

        aimees = client.get("/collections/aimees", headers=_h(jeton_bob))
        assert aimees.status_code == 200
        assert [c["nom"] for c in aimees.json()] == ["Seconde", "Première"]
        assert all(c["je_like"] for c in aimees.json())
        assert client.get("/collections/aimees", headers=_h(jeton)).json() == []

    def test_une_collection_redevenue_privee_disparait(
            self, client, jeton, bob, en_cache, pousseur):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        client.post(f"/collections/{id_collection}/like", headers=_h(jeton_bob))
        client.patch(f"/collections/{id_collection}", headers=_h(jeton),
                     json={"est_publique": False})
        assert client.get("/collections/aimees", headers=_h(jeton_bob)).json() == []


# --- signalement et suppression ----------------------------------------------

class TestSignalement:
    def test_signaler_masque_pour_celui_qui_signale(self, client, jeton, bob, en_cache,
                                                   envoyeur):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton_bob)
        reponse = client.post("/signalements", headers=_h(jeton), json={
            "id_collection": id_collection, "motif": "haine"})
        assert reponse.status_code == 201
        assert client.get(f"/collections/{id_collection}",
                          headers=_h(jeton)).status_code == 404
        assert f"collection #{id_collection}" in envoyeur.messages[-1][1]
        # deux fois : refusé
        assert client.post("/signalements", headers=_h(jeton), json={
            "id_collection": id_collection, "motif": "haine"}).status_code == 404

    def test_pas_de_signalement_de_la_sienne_ni_d_une_privee(self, client, jeton, bob):
        _, jeton_bob = bob
        la_mienne = _creer(client, jeton, est_publique=True)["id_collection"]
        privee = _creer(client, jeton_bob)["id_collection"]
        assert client.post("/signalements", headers=_h(jeton), json={
            "id_collection": la_mienne, "motif": "spam"}).status_code == 400
        # une collection privée ne se signale pas : la route dirait qu'elle existe
        assert client.post("/signalements", headers=_h(jeton), json={
            "id_collection": privee, "motif": "spam"}).status_code == 404

    def test_une_seule_cible(self, client, jeton, bob):
        id_bob, _ = bob
        assert client.post("/signalements", headers=_h(jeton), json={
            "id_collection": 1, "id_vise": id_bob, "motif": "spam"}).status_code == 422


class TestSuppression:
    def test_supprimer_une_collection_emporte_ses_likes(self, client, db, jeton, bob,
                                                        en_cache):
        _, jeton_bob = bob
        id_collection = _publique(client, jeton)
        client.post(f"/collections/{id_collection}/like", headers=_h(jeton_bob))
        assert client.delete(f"/collections/{id_collection}",
                             headers=_h(jeton)).status_code == 204
        assert client.get(f"/collections/{id_collection}",
                          headers=_h(jeton)).status_code == 404
        assert db.scalar(select(LikeCollection)) is None

    def test_supprimer_son_compte_emporte_ses_collections(self, client, db, jeton,
                                                         en_cache):
        _publique(client, jeton)
        assert client.delete("/utilisateurs/moi", headers=_h(jeton)).status_code == 204
        db.expire_all()
        assert db.scalar(select(Collection)) is None


# --- coût ------------------------------------------------------------------------

def test_le_nombre_de_requetes_ne_depend_pas_du_nombre_de_collections(
        client, db, jeton, en_cache):
    """Chaque requête SQL coûte environ 140 ms en prod : la liste ne doit pas
    faire une requête par collection (N+1)."""
    def requetes_pour_lister():
        requetes = []
        ecouteur = lambda *args: requetes.append(args[2])  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", ecouteur)
        try:
            assert client.get("/collections/moi", headers=_h(jeton)).status_code == 200
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", ecouteur)
        return len(requetes)

    _publique(client, jeton)
    avec_une = requetes_pour_lister()
    for _ in range(4):
        _publique(client, jeton)
    assert requetes_pour_lister() == avec_une
