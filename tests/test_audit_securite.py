# tests/test_audit_securite.py — correctifs de l'audit de sécurité du 13/12/2026.
# Chaque test rejoue l'attaque décrite dans l'audit et vérifie qu'elle échoue.
import re
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from starlette.datastructures import Headers

from core import limitation
from core.config import settings
from models import Utilisateur
from tests.conftest import DONNEES_INSCRIPTION
from tests.faux_tmdb import REF_SERIE


def _h(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def _connexion(client, identifiant, mdp=DONNEES_INSCRIPTION["mot_de_passe"]):
    return client.post("/auth/connexion", data={"username": identifiant, "password": mdp})


@contextmanager
def _quotas_actifs(monkeypatch):
    """Active les quotas par cible le temps d'un test (désactivés dans conftest)."""
    monkeypatch.setattr(settings, "RATE_LIMIT_ACTIF", True)
    limitation.reinitialiser_quotas_cibles()
    try:
        yield
    finally:
        limitation.reinitialiser_quotas_cibles()


# --- Révocation des sessions au changement de mot de passe ---

def test_reset_du_mot_de_passe_revoque_les_sessions(client, envoyeur, jeton):
    client.post("/auth/mot-de-passe-oublie",
                json={"adresse_mail": DONNEES_INSCRIPTION["adresse_mail"]})
    lien = re.search(r"jeton=([^\s&]+)", envoyeur.messages[-1][2]).group(1)
    reponse = client.post("/auth/reinitialiser-mot-de-passe", data={
        "jeton": lien, "mot_de_passe": "nouveaumdp456", "confirmation": "nouveaumdp456"})
    assert reponse.status_code == 200
    assert client.get("/utilisateurs/moi", headers=_h(jeton)).status_code == 401
    # une nouvelle connexion, elle, fonctionne
    nouveau = _connexion(client, DONNEES_INSCRIPTION["pseudo"], "nouveaumdp456").json()
    assert client.get("/utilisateurs/moi",
                      headers=_h(nouveau["access_token"])).status_code == 200


def test_google_sur_compte_verifie_garde_le_mot_de_passe(client, inscrire, monkeypatch):
    # compte vérifié : son mot de passe est prouvé, la liaison Google n'y touche pas
    inscrire()
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr("api.auth._verifier_token_google", lambda _t: {
        "email": DONNEES_INSCRIPTION["adresse_mail"], "email_verified": True})
    assert client.post("/auth/google", json={"id_token": "x"}).status_code == 200
    assert _connexion(client, DONNEES_INSCRIPTION["pseudo"]).status_code == 200


# --- Connexion : bcrypt et temps constant ---

def test_mot_de_passe_de_plus_de_72_octets_donne_401(client, inscrire):
    # bcrypt 5 lève une ValueError au-delà de 72 octets : c'était une 500
    inscrire()
    assert _connexion(client, DONNEES_INSCRIPTION["pseudo"], "é" * 50).status_code == 401


def test_compte_inexistant_paie_aussi_bcrypt(client, monkeypatch):
    # sans bcrypt sur un compte inconnu, la durée de réponse trahirait son absence
    import bcrypt
    appels = []
    vrai = bcrypt.checkpw
    monkeypatch.setattr(bcrypt, "checkpw", lambda *a: appels.append(1) or vrai(*a))
    assert _connexion(client, "personne@example.com", "peuimporte").status_code == 401
    assert appels


# --- Quotas par cible (indépendants de l'IP) ---

def test_echecs_repetes_sur_un_compte_le_verrouillent(client, inscrire, monkeypatch):
    inscrire()
    with _quotas_actifs(monkeypatch):
        codes = [_connexion(client, DONNEES_INSCRIPTION["pseudo"], "mauvais").status_code
                 for _ in range(11)]
        # même le bon mot de passe est refusé tant que dure le verrou
        bon = _connexion(client, DONNEES_INSCRIPTION["pseudo"]).status_code
    assert codes[:10] == [401] * 10
    assert codes[10] == 429
    assert bon == 429


def test_le_verrou_ignore_la_casse(client, inscrire, monkeypatch):
    with _quotas_actifs(monkeypatch):
        for i in range(10):
            _connexion(client, "Cible@Example.com" if i % 2 else "cible@example.com", "x")
        assert _connexion(client, "CIBLE@example.com", "x").status_code == 429


def test_une_adresse_ne_recoit_pas_plus_de_5_mails_par_heure(
        client, inscrire, envoyeur, monkeypatch):
    inscrire()
    with _quotas_actifs(monkeypatch):
        codes = [client.post("/auth/mot-de-passe-oublie",
                             json={"adresse_mail": DONNEES_INSCRIPTION["adresse_mail"]}
                             ).status_code for _ in range(7)]
    assert codes == [202] * 5 + [429] * 2
    assert len(envoyeur.messages) <= 5 + 1  # + le mail de l'inscription


def test_le_quota_mail_ne_revele_pas_l_existence_du_compte(client, monkeypatch):
    # adresse inconnue : même quota, même 429 — le code ne dit rien du compte
    with _quotas_actifs(monkeypatch):
        codes = [client.post("/auth/renvoyer-verification",
                             json={"adresse_mail": "inconnu@example.com"}).status_code
                 for _ in range(6)]
    assert codes == [202] * 5 + [429]


def test_inscriptions_repetees_n_inondent_pas_le_proprietaire(
        client, inscrire, envoyeur, monkeypatch):
    inscrire()
    with _quotas_actifs(monkeypatch):
        codes = [client.post("/utilisateurs", json={
            **DONNEES_INSCRIPTION, "pseudo": f"autre{i}"}).status_code for i in range(7)]
    assert codes.count(429) == 2


# --- Adresse IP derrière les proxys ---

def _requete(xff: list[str] | None, client="10.0.0.1"):
    brut = [("x-forwarded-for", v) for v in (xff or [])]
    return SimpleNamespace(headers=Headers(raw=[(k.encode(), v.encode()) for k, v in brut]),
                           client=SimpleNamespace(host=client))


@pytest.mark.parametrize("xff, attendu", [
    # Render : client → Cloudflare (ajoute l'IP du client) → Render (ajoute Cloudflare)
    (["203.0.113.7, 104.22.17.40"], "203.0.113.7"),
    # le client tente d'imposer une IP : elle reste à gauche, ignorée
    (["1.2.3.4, 203.0.113.7, 104.22.17.40"], "203.0.113.7"),
    (["1.2.3.4", "203.0.113.7, 104.22.17.40"], "203.0.113.7"),  # en-têtes multiples
    # chaîne incomplète (n'est pas passée par les proxys attendus) : adresse du pair
    (["104.22.17.40"], "10.0.0.1"),
    (None, "10.0.0.1"),
])
def test_ip_client_ignore_ce_que_le_client_ecrit(monkeypatch, xff, attendu):
    monkeypatch.setattr(settings, "NB_PROXIES_DE_CONFIANCE", 2)
    assert limitation.ip_client(_requete(xff)) == attendu


def test_ip_client_en_direct_ignore_x_forwarded_for(monkeypatch):
    monkeypatch.setattr(settings, "NB_PROXIES_DE_CONFIANCE", 0)
    assert limitation.ip_client(_requete(["1.2.3.4"])) == "10.0.0.1"


# --- Blocage : plus de contournement par /avis ---

def _deux_comptes_et_un_avis(client, db, jeton, inscrire):
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    jeton_bob = _connexion(client, "bob").json()["access_token"]
    id_bob = db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == "bob"))
    id_serie = client.post(f"/series/{REF_SERIE}/suivre", headers=_h(jeton)).json()["id_serie"]
    id_avis = client.post("/avis", headers=_h(jeton), json={
        "id_serie": id_serie, "note": 8, "commentaire": "Très bien"}).json()["id_avis"]
    return id_bob, jeton_bob, id_serie, id_avis


def test_la_personne_bloquee_ne_lit_plus_mes_avis(client, db, jeton, inscrire):
    id_bob, jeton_bob, id_serie, id_avis = _deux_comptes_et_un_avis(
        client, db, jeton, inscrire)
    assert len(client.get("/avis", headers=_h(jeton_bob),
                          params={"id_serie": id_serie}).json()) == 1
    client.post(f"/utilisateurs/{id_bob}/bloquer", headers=_h(jeton))
    assert client.get("/avis", headers=_h(jeton_bob),
                      params={"id_serie": id_serie}).json() == []
    assert client.get(f"/avis/{id_avis}", headers=_h(jeton_bob)).status_code == 404
    # l'auteur, lui, voit toujours son avis
    assert client.get(f"/avis/{id_avis}", headers=_h(jeton)).status_code == 200


def test_liste_des_avis_bornee(client, db, jeton, inscrire):
    _, jeton_bob, id_serie, _ = _deux_comptes_et_un_avis(client, db, jeton, inscrire)
    assert client.get("/avis", headers=_h(jeton_bob),
                      params={"id_serie": id_serie, "limite": 500}).status_code == 422


# --- Divers ---

def test_secret_cron_non_ascii_donne_403(client, monkeypatch):
    monkeypatch.setattr(settings, "CRON_SECRET", "secret")
    reponse = client.post("/taches/scan-diffusions",
                          headers={"X-Cron-Secret": "sécret".encode("utf-8")})
    assert reponse.status_code == 403  # et non 500


def test_recherche_utilisateurs_pourcent_ne_liste_pas_tout(client, jeton, inscrire):
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    assert client.get("/search/utilisateurs", headers=_h(jeton),
                      params={"q": "%"}).json() == []
    assert len(client.get("/search/utilisateurs", headers=_h(jeton),
                          params={"q": "bo"}).json()) == 1
