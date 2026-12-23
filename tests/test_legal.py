# tests/test_legal.py — pages légales publiques.
# Elles conditionnent la fiche App Store : une URL absente, en erreur ou vide de
# l'identité de l'éditeur est un motif de rejet, et un manquement légal.
import html

import pytest

from core.config import settings

PAGES = ["/mentions-legales", "/confidentialite"]


@pytest.fixture()
def editeur_configure(monkeypatch):
    monkeypatch.setattr(settings, "EDITEUR_NOM", "Jean Exemple")
    monkeypatch.setattr(settings, "CONTACT_EMAIL", "contact@example.com")


@pytest.mark.parametrize("chemin", PAGES)
def test_page_publique_et_sans_jeton(client, chemin):
    reponse = client.get(chemin)
    assert reponse.status_code == 200
    assert reponse.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("chemin", PAGES)
def test_identite_affichee(client, chemin, editeur_configure):
    corps = client.get(chemin).text
    assert "Jean Exemple" in corps
    assert "contact@example.com" in corps


@pytest.mark.parametrize("chemin", PAGES)
def test_edition_a_titre_non_professionnel(client, chemin, editeur_configure):
    # projet personnel : ni siège, ni SIRET, ni statut d'entreprise sur les pages
    corps = " ".join(client.get(chemin).text.split())
    assert "à titre non professionnel" in corps
    for mention in ("ntrepreneur", "iège", "SIRET", "TVA"):
        assert mention not in corps


def test_mentions_donnent_l_adresse_des_hebergeurs(client):
    # contrepartie légale : un éditeur non professionnel ne peut taire son adresse
    # que si la page donne le nom et l'adresse de son hébergeur
    corps = html.unescape(client.get("/mentions-legales").text)
    for valeur in (settings.HEBERGEUR, settings.HEBERGEUR_ADRESSE,
                   settings.HEBERGEUR_BDD, settings.HEBERGEUR_BDD_ADRESSE):
        assert valeur and valeur in corps


@pytest.mark.parametrize("chemin", PAGES)
def test_dit_ou_sont_les_serveurs(client, chemin):
    # l'adresse d'un hébergeur est celle de son siège : sans le lieu des serveurs,
    # la page laissait croire que les données étaient stockées à San Francisco
    corps = " ".join(html.unescape(client.get(chemin).text).split())
    assert f"serveurs situés {settings.HEBERGEUR_LIEU}" in corps
    assert f"serveurs situés {settings.HEBERGEUR_BDD_LIEU}" in corps


@pytest.mark.parametrize("chemin", PAGES)
def test_identite_manquante_bien_visible(client, chemin, monkeypatch):
    # une identité oubliée doit sauter aux yeux sur la page, pas laisser un blanc
    for champ in ("EDITEUR_NOM", "CONTACT_EMAIL"):
        monkeypatch.setattr(settings, champ, "")
    assert "(à compléter)" in client.get(chemin).text


def test_attribution_tmdb(client):
    # exigée par les conditions d'utilisation de l'API TMDB, au mot près
    assert ("This product uses the TMDB API but is not endorsed or certified by TMDB"
            in client.get("/mentions-legales").text)


def test_confidentialite_decrit_la_suppression_de_compte(client):
    # le reviewer App Store cherche ce chemin, et le RGPD l'exige
    corps = client.get("/confidentialite").text
    assert "Supprimer mon compte" in corps
    assert "immédiat et définitif" in corps


def test_confidentialite_annonce_les_droits_et_la_cnil(client):
    corps = client.get("/confidentialite").text
    assert "cnil.fr" in corps
    for droit in ("rectification", "effacement", "portabilité", "opposition"):
        assert droit in corps


def test_supprimer_son_compte_sans_l_app(client, editeur_configure):
    # exigé par Google Play : l'adresse de cette page figure sur la fiche
    r = client.get("/supprimer-mon-compte")
    assert r.status_code == 200 and "SyncWatch" in r.text
    assert "mailto:contact@example.com?subject=" in r.text
    assert "/supprimer-mon-compte" in client.get("/confidentialite").text


def test_les_deux_pages_se_citent(client):
    # App Store Connect demande une URL de confidentialité : elle doit être trouvable
    assert "/confidentialite" in client.get("/mentions-legales").text
    assert "/mentions-legales" in client.get("/confidentialite").text


def test_la_confidentialite_dit_ce_qui_sort_de_l_app(client):
    corps = " ".join(client.get("/confidentialite").text.split())
    assert "Sur le web, au moyen d'un lien" in corps
    assert "désactivée par défaut" in corps
    # le temps passé n'est montré à personne d'autre : la page ne doit pas dire le contraire
    assert "temps total passé" not in corps and "le temps passé" not in corps
