# tests/test_partage.py — pages web des liens partagés : ce qu'elles montrent, et
# surtout ce qu'elles ne montrent pas à quelqu'un sans compte.
import html

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from core.config import Settings, settings
from models import Collection, ElementCollection, Utilisateur
from services import partage_service
from tests.test_stats_detail import Historique


@pytest.fixture(autouse=True)
def contact_neutre(monkeypatch):
    """L'adresse du .env local peut contenir le pseudo que les tests cherchent."""
    monkeypatch.setattr(settings, "CONTACT_EMAIL", "contact@exemple.fr")


@pytest.fixture()
def moi(db, jeton):
    return db.scalar(select(Utilisateur).where(Utilisateur.pseudo == "celian"))


@pytest.fixture()
def h(db, moi):
    return Historique(db, moi.id_utilisateur)


def _partager(db, utilisateur):
    utilisateur.profil_partage = True
    db.commit()


class TestLiensUniversels:
    def test_fichier_lu_par_apple(self, client):
        r = client.get("/.well-known/apple-app-site-association", follow_redirects=False)
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/json"
        details = r.json()["applinks"]["details"][0]
        assert details["appIDs"] == ["TGNS2XHL82.com.syncwatch.syncwatchMobile"]
        # les pages légales et le mot de passe oublié restent dans le navigateur
        assert [c["/"] for c in details["components"]] == ["/u/*", "/s/*", "/f/*", "/c/*"]

    CLE_A, CLE_B = ":".join(["0A"] * 32), ":".join(["FF"] * 32)

    def test_fichier_lu_par_google(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EMPREINTES_ANDROID", f"{self.CLE_A}, {self.CLE_B}")
        r = client.get("/.well-known/assetlinks.json", follow_redirects=False)
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/json"
        [association] = r.json()
        assert association["relation"] == ["delegate_permission/common.handle_all_urls"]
        assert association["target"] == {
            "namespace": "android_app",
            "package_name": "com.syncwatch.syncwatch_mobile",
            "sha256_cert_fingerprints": [self.CLE_A, self.CLE_B]}

    def test_sans_app_android_le_fichier_n_autorise_personne(self, client, monkeypatch):
        monkeypatch.setattr(settings, "EMPREINTES_ANDROID", "")
        assert client.get("/.well-known/assetlinks.json").json() == []

    @pytest.mark.parametrize("abimee", ["0A:0B", ":".join(["0a"] * 32), "SHA256: " + CLE_A])
    def test_une_empreinte_mal_collee_se_voit(self, monkeypatch, abimee):
        monkeypatch.setenv("EMPREINTES_ANDROID", f"{self.CLE_A},{abimee}")
        with pytest.raises(ValidationError, match="EMPREINTES_ANDROID"):
            Settings(_env_file=None)


class TestStores:
    PLAY = "https://play.google.com/store/apps/details?id=com.syncwatch.syncwatch_mobile"

    def test_google_play_une_fois_l_app_publiee(self, client, monkeypatch):
        monkeypatch.setattr(settings, "URL_PLAY_STORE", self.PLAY)
        page = client.get("/u/personne").text
        assert self.PLAY in page and "https://apps.apple.com/" in page

    def test_pas_de_google_play_avant(self, client, monkeypatch):
        monkeypatch.setattr(settings, "URL_PLAY_STORE", "")
        page = client.get("/u/personne").text
        assert "Google Play" not in page and "Télécharger sur l'App Store" in page


class TestProfil:
    def test_partage_active(self, client, db, moi, h):
        serie, film = h.serie("Lost", genres=["Drame"], duree=60), h.film("Heat", duree=120)
        serie.affiche = "/lost.jpg"
        h.vu(serie, 1)
        h.film_vu(film)
        client.put("/utilisateurs/moi/epingles",
                   headers={"Authorization": f"Bearer {_jeton(client)}"},
                   json={"series": [serie.reference_tmdb], "films": [film.reference_tmdb]})
        _partager(db, moi)
        r = client.get("/u/celian")
        assert r.status_code == 200
        for attendu in ("celian", "1 série · 1 film", "Drame", "Lost", "Heat",
                        "https://image.tmdb.org/t/p/w342/lost.jpg",
                        "https://apps.apple.com/fr/app/sync-watch/id6809040399",
                        "syncwatch://u/celian", "not endorsed or certified by TMDB"):
            assert attendu in r.text, attendu

    def test_jamais_l_adresse_ni_les_avis_ni_le_temps_passe(self, client, db, moi, h):
        serie = h.serie("Lost", duree=60)
        h.vu(serie, 1)
        h.note(3, serie=serie)
        _partager(db, moi)
        page = client.get("/u/celian").text
        assert "1 h" not in page and "60 min" not in page and "écran" not in page
        assert "celian@example.com" not in page
        assert "Lost" not in page  # noté et suivi, mais pas épinglé

    def test_non_partage_et_inconnu_sont_indiscernables(self, client, moi):
        ferme, inconnu = client.get("/u/celian"), client.get("/u/inconnu42")
        assert ferme.status_code == inconnu.status_code == 404
        assert ferme.text.replace("celian", "X") == inconnu.text.replace("inconnu42", "X")

    def test_couper_le_partage_agit_aussitot(self, client, db, moi):
        _partager(db, moi)
        r = client.get("/u/celian")
        assert (r.status_code, r.headers["cache-control"]) == (200, "no-store")
        moi.profil_partage = False
        db.commit()
        assert client.get("/u/celian").status_code == 404

    def test_compte_suspendu(self, client, db, moi):
        _partager(db, moi)
        moi.statut_compte = "suspendu"
        db.commit()
        assert client.get("/u/celian").status_code == 404

    def test_pseudo_echappe(self, client, db, moi):
        # l'inscription refuse déjà ces caractères : ceinture et bretelles
        moi.pseudo = '<i>x&"'
        _partager(db, moi)
        page = client.get("/u/%3Ci%3Ex%26%22")
        assert page.status_code == 200
        assert "<i>" not in page.text
        assert "&lt;i&gt;x&amp;&quot;" in page.text

    def test_pseudo_avec_espace_et_accent(self, client, db, moi):
        moi.pseudo = "Léa du 13"
        _partager(db, moi)
        lien = partage_service.lien_profil("Léa du 13")
        assert lien == f"{settings.URL_PUBLIQUE}/u/L%C3%A9a%20du%2013"
        r = client.get(lien.removeprefix(settings.URL_PUBLIQUE))
        assert r.status_code == 200
        assert "Léa du 13" in r.text
        assert "syncwatch://u/L%C3%A9a%20du%2013" in r.text

    def test_en_tetes(self, client, db, moi):
        _partager(db, moi)
        entetes = client.get("/u/celian").headers
        assert entetes["x-robots-tag"] == "noindex"
        assert entetes["referrer-policy"] == "no-referrer"
        assert "script-src" not in entetes["content-security-policy"]
        assert "default-src 'none'" in entetes["content-security-policy"]


class TestInvitation:
    def test_sans_profil_partage_elle_marche_sans_rien_devoiler(self, client, moi):
        reel, inconnu = client.get("/u/celian?i=1"), client.get("/u/inconnu42?i=1")
        assert reel.status_code == inconnu.status_code == 200
        assert "On t'invite sur SyncWatch" in html.unescape(reel.text)
        # rien ne dit si le compte existe
        assert reel.text.replace("celian", "X") == inconnu.text.replace("inconnu42", "X")
        assert "syncwatch://u/celian?i=1" in reel.text

    def test_avec_profil_partage_elle_dit_qui_invite(self, client, db, moi):
        _partager(db, moi)
        page = html.unescape(client.get("/u/celian?i=1").text)
        assert "celian t'invite sur SyncWatch" in page


class TestTitres:
    def test_serie_et_film(self, client, h):
        serie, film = h.serie("Lost", genres=["Drame"]), h.film("Heat")
        serie.synopsis = "Un avion s'écrase. " * 20
        page = client.get(f"/s/{serie.reference_tmdb}")
        assert page.status_code == 200
        assert "Lost" in page.text and "Drame" in page.text
        assert client.get(f"/f/{film.reference_tmdb}").status_code == 200
        # une référence de série n'ouvre pas un film
        assert client.get(f"/f/{serie.reference_tmdb}").status_code == 404

    def test_un_titre_absent_du_cache_n_appelle_pas_tmdb(self, client, tmdb_faux):
        avant = dict(tmdb_faux.compteurs)
        assert client.get("/s/4901").status_code == 404
        assert dict(tmdb_faux.compteurs) == avant

    @pytest.mark.parametrize("reference", ["abc", "1' OR 1=1", "٣", "9" * 30])
    def test_references_farfelues(self, client, reference):
        assert client.get(f"/s/{reference}").status_code == 404


class TestCollections:
    @pytest.fixture()
    def collection(self, db, moi, h):
        c = Collection(id_utilisateur=moi.id_utilisateur, nom="Séries <de> Noël",
                       description="À voir au chaud", est_publique=True)
        db.add(c)
        db.flush()
        db.add(ElementCollection(id_collection=c.id_collection, position=1,
                                 id_serie=h.serie("Lost").id_serie))
        db.commit()
        return c

    def _page(self, client, collection):
        lien = partage_service.lien_collection(collection.id_collection)
        return client.get(lien.removeprefix(settings.URL_PUBLIQUE))

    def test_publique(self, client, collection):
        r = self._page(client, collection)
        assert r.status_code == 200
        assert "Séries &lt;de&gt; Noël" in r.text and "<de>" not in r.text
        assert "1 titre" in r.text and "Lost" in r.text

    def test_l_auteur_n_est_nomme_que_s_il_partage_son_profil(self, client, db, moi, collection):
        assert "celian" not in self._page(client, collection).text
        _partager(db, moi)
        assert "par celian" in self._page(client, collection).text

    def test_repassee_privee(self, client, db, collection):
        collection.est_publique = False
        db.commit()
        assert self._page(client, collection).status_code == 404

    def test_on_ne_devine_pas_un_lien(self, client, collection):
        id_ = collection.id_collection
        for cle in (str(id_), f"{id_}-", f"{id_}-{'0' * 16}", f"{id_}-é",
                    f"{id_}-{partage_service.signature_collection(id_ + 1)}"):
            assert client.get(f"/c/{cle}").status_code == 404, cle

    def test_le_lien_n_est_donne_que_si_elle_est_publique(self, client, db, collection):
        entetes = {"Authorization": f"Bearer {_jeton(client)}"}
        chemin = f"/collections/{collection.id_collection}"
        assert client.get(chemin, headers=entetes).json()["lien"] == \
            partage_service.lien_collection(collection.id_collection)
        r = client.patch(chemin, headers=entetes, json={"est_publique": False})
        assert r.json()["lien"] is None


def _jeton(client):
    return client.post("/auth/connexion", data={
        "username": "celian", "password": "motdepasse123"}).json()["access_token"]


@pytest.mark.parametrize("nom", ["URL_PUBLIQUE", "URL_BASE_API"])
def test_l_ancien_nom_de_variable_marche_encore(monkeypatch, nom):
    """Render porte encore URL_BASE_API : l'ignorer ferait pointer les liens des
    mails vers localhost, sans aucune erreur."""
    monkeypatch.delenv("URL_PUBLIQUE", raising=False)
    monkeypatch.delenv("URL_BASE_API", raising=False)
    monkeypatch.setenv(nom, "https://exemple.fr")
    assert Settings(_env_file=None).URL_PUBLIQUE == "https://exemple.fr"


class TestDansUnNavigateur:
    """Une adresse tapée à la main donne une page, jamais du JSON brut."""

    NAVIGATEUR = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    # inconnue, réservée aux connectés, faite pour autre chose, lien de mail coupé
    RIEN_A_MONTRER = [("/nimporte-quoi", 404), ("/stats", 401),
                      ("/auth/connexion", 405), ("/auth/verifier-email", 422)]

    @pytest.mark.parametrize(("adresse", "code"), [("/", 404), *RIEN_A_MONTRER])
    def test_rien_ici(self, client, adresse, code):
        r = client.get(adresse, headers=self.NAVIGATEUR)
        assert r.status_code == code
        assert r.headers["content-type"].startswith("text/html")
        assert "Il n'y a rien ici" in r.text
        assert "https://apps.apple.com/fr/app/sync-watch/id6809040399" in r.text
        assert r.headers["x-robots-tag"] == "noindex"

    @pytest.mark.parametrize(("adresse", "code"), RIEN_A_MONTRER)
    def test_l_app_garde_ses_reponses(self, client, adresse, code):
        """Elle ne demande pas de HTML : elle lit la phrase dans `detail`."""
        r = client.get(adresse)
        assert r.status_code == code
        assert isinstance(r.json()["detail"], str)

    def test_l_accueil_du_site_presente_l_app(self, client, monkeypatch):
        monkeypatch.setattr(settings, "URL_PUBLIQUE", "https://syncwatch.fr")
        r = client.get("https://syncwatch.fr/", headers=self.NAVIGATEUR)
        assert r.status_code == 200
        assert "Suis tes séries et tes films" in r.text
        assert "https://apps.apple.com/fr/app/sync-watch/id6809040399" in r.text
        # la même adresse sur l'API n'a rien à présenter
        r = client.get("https://api.syncwatch.fr/", headers=self.NAVIGATEUR)
        assert r.status_code == 404 and "Il n'y a rien ici" in r.text

    def test_l_adresse_demandee_n_est_pas_recopiee(self, client):
        r = client.get("/<script>alert(1)</script>", headers=self.NAVIGATEUR)
        assert "Il n'y a rien ici" in r.text and "alert(1)" not in r.text
