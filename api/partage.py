# api/partage.py — les pages de syncwatch.fr derrière un lien partagé.
#
# Sur un téléphone où l'app est installée, ces pages ne s'affichent jamais : iOS et
# Android ouvrent l'app (cf. association_ios et association_android). Elles servent
# aux autres, et ne montrent donc que ce que la personne a choisi de rendre public.
#
# S'y ajoutent l'accueil du site et « Il n'y a rien ici », pour qu'une adresse
# tapée à la main ne tombe pas sur du JSON.
import html
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from core.config import settings
from core.gabarits import rendre
from core.limitation import LIMITE_PARTAGE, limiteur
from db.database import get_db
from models import (Collection, Film, Serie, SuivreSerie, Utilisateur,
                    VisionnerFilm)
from schemas.recherche import ResultatRecherche
from services import collection_service, partage_service, profil_service

router = APIRouter()

# Publics par nature : ils figurent dans l'app et dans le fichier lu par Apple.
APP_IOS = "TGNS2XHL82.com.syncwatch.syncwatchMobile"
APP_ANDROID = "com.syncwatch.syncwatch_mobile"
URL_APP_STORE = "https://apps.apple.com/fr/app/sync-watch/id6809040399"
ID_APP_STORE = "6809040399"

IMAGES_TMDB = "https://image.tmdb.org/t/p"
NB_AFFICHES_COLLECTION = 12
LONGUEUR_RESUME = 160  # description montrée dans l'aperçu d'un message
PRESENTATION = "Suis tes séries et tes films avec tes amis."

ENTETES = {
    # rien d'exécutable sur ces pages : un texte mal échappé resterait inerte
    "Content-Security-Policy": (
        "default-src 'none'; img-src https://image.tmdb.org https://api.dicebear.com; "
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    # TMDB et DiceBear servent les images : ils n'ont pas à savoir quel profil est lu
    "Referrer-Policy": "no-referrer",
    # un lien se partage de main en main, il ne se trouve pas sur Google
    "X-Robots-Tag": "noindex",
    # couper le partage doit se voir tout de suite
    "Cache-Control": "no-store",
}


def _accord(nombre: int, mot: str) -> str:
    # « série » et « film » : un « s » suffit
    return f"{nombre} {mot}{'s' if nombre > 1 else ''}"


def _boutons_stores() -> str:
    """Le bouton de l'App Store, et celui de Google Play une fois l'app publiée."""
    if not settings.URL_PLAY_STORE:
        return f'<a class="bouton" href="{URL_APP_STORE}">Télécharger sur l\'App Store</a>'
    return (f'<div class="stores"><a class="bouton" href="{URL_APP_STORE}">App Store</a>'
            f'<a class="bouton" href="{html.escape(settings.URL_PLAY_STORE)}">'
            "Google Play</a></div>")


def _page(*, chemin: str, titre: str, corps: str, description: str,
          image: str | None = None, note: str = "", code: int = 200) -> HTMLResponse:
    """Enveloppe commune. `corps` est du HTML déjà échappé ; le reste, du texte."""
    lien = f"{settings.URL_PUBLIQUE}{chemin}"
    balise_image = (f'<meta property="og:image" content="{html.escape(image)}">'
                    if image else "")
    contact = html.escape(settings.CONTACT_EMAIL)
    return HTMLResponse(rendre(
        "partage.html", titre=html.escape(titre), description=html.escape(description),
        balise_image=balise_image, lien=html.escape(lien),
        lien_app=html.escape(f"syncwatch:/{chemin}"), id_app_store=ID_APP_STORE,
        boutons_stores=_boutons_stores(),
        corps=corps, note=html.escape(note),
        signaler=(f' · <a href="mailto:{contact}">Un problème&nbsp;?</a>'
                  if contact else ""),
    ), status_code=code, headers=ENTETES)


def _introuvable(chemin: str, quoi: str) -> HTMLResponse:
    """La même page que la cible n'existe pas ou qu'elle ne soit pas partagée :
    la distinguer dirait à un inconnu quels pseudos existent."""
    return _page(chemin=chemin, titre="Ça se passe dans l'app",
                 corps=("<h1>Ça se passe dans l'app</h1>"
                        f"<p class=\"doux\">{html.escape(quoi)}</p>"),
                 description=PRESENTATION, code=404)


def dans_un_navigateur(request: Request) -> bool:
    """Un navigateur demande du HTML ; l'app ne précise rien et attend du JSON."""
    return request.method == "GET" and "text/html" in request.headers.get("accept", "")


def page_vide(code: int = 404) -> HTMLResponse:
    return _page(chemin="/", titre="Il n'y a rien ici",
                 corps=("<h1>Il n'y a rien ici</h1><p class=\"doux\">"
                        "Cette page n'existe pas, ou le lien ne marche plus.</p>"),
                 description=PRESENTATION, code=code)


def page_accueil(request: Request) -> HTMLResponse:
    """L'adresse nue : l'app en deux mots sur le site, rien sur celle de l'API."""
    if request.url.hostname != urlsplit(settings.URL_PUBLIQUE).hostname:
        return page_vide()
    return _page(chemin="/", titre="SyncWatch",
                 corps=("<h1>Suis tes séries et tes films</h1>"
                        '<p class="doux">Et vois ce que regardent tes amis.</p>'),
                 description=PRESENTATION)


def _affiches(titres: list[ResultatRecherche], classe: str = "") -> str:
    def carte(t: ResultatRecherche) -> str:
        nom = html.escape(t.titre)
        if not t.affiche:
            return f'<li><span class="sans-affiche">{nom}</span></li>'
        return (f'<li><img src="{IMAGES_TMDB}/w342{html.escape(t.affiche)}" '
                f'alt="{nom}" width="342" height="513" loading="lazy"></li>')
    return (f'<ul class="affiches {classe}">' + "".join(carte(t) for t in titres)
            + "</ul>")


def _genres(libelles: list[str]) -> str:
    if not libelles:
        return ""
    return ('<p class="genres">' + "".join(
        f"<span>{html.escape(g)}</span>" for g in libelles) + "</p>")


def _avatar(utilisateur: Utilisateur) -> str:
    if utilisateur.avatar:
        return (f'<img class="avatar" src="{html.escape(utilisateur.avatar)}" '
                'alt="" width="96" height="96">')
    return f'<span class="avatar">{html.escape(utilisateur.pseudo[:2].upper())}</span>'


@router.get("/.well-known/apple-app-site-association")
def association_ios():
    """Dit à iOS d'ouvrir ces liens dans l'app. Lu par les serveurs d'Apple, à
    cette adresse exacte, sans redirection."""
    return JSONResponse({"applinks": {"details": [{
        "appIDs": [APP_IOS],
        "components": [{"/": f"/{prefixe}/*"} for prefixe in ("u", "s", "f", "c")],
    }]}})


@router.get("/.well-known/assetlinks.json")
def association_android():
    """La même chose pour Android, qui compare ces empreintes à la signature de
    l'app installée. Lu par les serveurs de Google, sans redirection."""
    empreintes = [e.strip() for e in settings.EMPREINTES_ANDROID.split(",") if e.strip()]
    if not empreintes:
        return JSONResponse([])
    return JSONResponse([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": APP_ANDROID,
                   "sha256_cert_fingerprints": empreintes},
    }])


@router.api_route("/u/{pseudo}", methods=["GET", "HEAD"], response_class=HTMLResponse)
@limiteur.limit(LIMITE_PARTAGE)
def page_profil(request: Request, pseudo: str, i: str = "",
                db: Session = Depends(get_db)):
    """Un profil, si la personne a activé son lien. `i` = une invitation : elle
    marche sans profil partagé, mais ne montre alors rien de personne."""
    invitation = i == "1"
    chemin = partage_service.lien_profil(pseudo).removeprefix(settings.URL_PUBLIQUE)
    if invitation:
        chemin += "?i=1"

    personne = db.scalar(select(Utilisateur).where(
        Utilisateur.pseudo == pseudo, Utilisateur.statut_compte == "actif",
        Utilisateur.profil_partage.is_(True)))
    if personne is None:
        if not invitation:
            return _introuvable(chemin, "Ce profil n'est visible que dans SyncWatch.")
        return _page(
            chemin=chemin, titre="On t'invite sur SyncWatch",
            corps=("<h1>On t'invite sur SyncWatch</h1>"
                   "<p class=\"doux\">Suis tes séries et tes films, et vois ce que "
                   "regardent tes amis.</p>"),
            description=PRESENTATION,
            note="Une fois l'app installée, rouvre ce lien pour retrouver "
                 "la personne qui t'invite.")

    uid = personne.id_utilisateur
    vitrine = profil_service.vitrine(db, uid)
    nb_series, nb_films = db.execute(select(
        select(func.count()).select_from(SuivreSerie)
        .where(SuivreSerie.id_utilisateur == uid).scalar_subquery(),
        select(func.count(VisionnerFilm.id_film.distinct()))
        .where(VisionnerFilm.id_utilisateur == uid).scalar_subquery())).one()

    compteurs = f"{_accord(nb_series, 'série')} · {_accord(nb_films, 'film')}"
    morceaux = [_avatar(personne)]
    if invitation:
        morceaux.append('<p class="surtitre">Invitation de</p>')
    morceaux.append(f"<h1>{html.escape(personne.pseudo)}</h1>")
    morceaux.append(f'<p class="doux">{compteurs}</p>')
    morceaux.append(_genres(vitrine.genres))
    if vitrine.epingles.series:
        morceaux.append("<h2>Séries préférées</h2>" + _affiches(vitrine.epingles.series))
    if vitrine.epingles.films:
        morceaux.append("<h2>Films préférés</h2>" + _affiches(vitrine.epingles.films))

    return _page(
        chemin=chemin,
        titre=(f"{personne.pseudo} t'invite sur SyncWatch" if invitation
               else f"{personne.pseudo} sur SyncWatch"),
        corps="".join(morceaux),
        description=compteurs,
        image=personne.avatar,
        note=f"Une fois l'app installée, rouvre ce lien pour retrouver {personne.pseudo}.")


def _page_titre(db: Session, chemin: str, modele, reference: str) -> HTMLResponse:
    """Une série ou un film. Lu dans le cache seulement : la fiche partagée vient
    d'être ouverte dans l'app, donc elle y est. Interroger TMDB d'ici laisserait
    n'importe qui, sans compte, remplir la base."""
    titre = None
    if re.fullmatch(r"[0-9]{1,9}", reference):
        titre = db.scalar(select(modele).options(selectinload(modele.genres))
                          .where(modele.reference_tmdb == int(reference)))
    if titre is None:
        return _introuvable(chemin, "Cette fiche s'ouvre dans SyncWatch.")

    resume = (ResultatRecherche.depuis_serie(titre) if modele is Serie
              else ResultatRecherche.depuis_film(titre))
    annee = f" ({resume.date_sortie.year})" if resume.date_sortie else ""
    synopsis = (titre.synopsis or "").strip()
    corps = (_affiches([resume], "seule") + f"<h1>{html.escape(titre.titre)}</h1>"
             + (f'<p class="doux">{resume.date_sortie.year}</p>' if annee else "")
             + _genres([g.libelle for g in titre.genres])
             + (f'<p class="synopsis">{html.escape(synopsis)}</p>' if synopsis else ""))
    if len(synopsis) > LONGUEUR_RESUME:
        synopsis = synopsis[:LONGUEUR_RESUME].rsplit(" ", 1)[0] + "…"
    return _page(
        chemin=chemin, titre=f"{titre.titre}{annee}", corps=corps,
        description=synopsis or "À suivre sur SyncWatch.",
        image=f"{IMAGES_TMDB}/w500{titre.affiche}" if titre.affiche else None)


@router.api_route("/s/{reference}", methods=["GET", "HEAD"], response_class=HTMLResponse)
@limiteur.limit(LIMITE_PARTAGE)
def page_serie(request: Request, reference: str, db: Session = Depends(get_db)):
    return _page_titre(db, request.url.path, Serie, reference)


@router.api_route("/f/{reference}", methods=["GET", "HEAD"], response_class=HTMLResponse)
@limiteur.limit(LIMITE_PARTAGE)
def page_film(request: Request, reference: str, db: Session = Depends(get_db)):
    return _page_titre(db, request.url.path, Film, reference)


@router.api_route("/c/{cle}", methods=["GET", "HEAD"], response_class=HTMLResponse)
@limiteur.limit(LIMITE_PARTAGE)
def page_collection(request: Request, cle: str, db: Session = Depends(get_db)):
    """Une collection publique, par son lien signé."""
    id_collection = partage_service.id_collection_signee(cle)
    ligne = None if id_collection is None else db.execute(
        select(Collection, Utilisateur)
        .join(Utilisateur, Utilisateur.id_utilisateur == Collection.id_utilisateur)
        .where(Collection.id_collection == id_collection,
               Collection.est_publique.is_(True),
               Utilisateur.statut_compte == "actif")).one_or_none()
    if ligne is None:
        return _introuvable(request.url.path, "Cette collection s'ouvre dans SyncWatch.")

    collection, auteur = ligne
    elements = collection_service.elements(db, collection.id_collection)
    nombre = f"{len(elements)} titre{'s' if len(elements) > 1 else ''}"
    # le nom de l'auteur ne sort de l'app que s'il partage son profil
    detail = f"{nombre} · par {auteur.pseudo}" if auteur.profil_partage else nombre
    description = (collection.description or "").strip()
    affiches = [ResultatRecherche(
        reference_tmdb=e.reference_tmdb, type=e.type, titre=e.titre, affiche=e.affiche,
        date_sortie=e.date_sortie, note_moyenne=e.note_moyenne) for e in elements]
    premiere = next((a.affiche for a in affiches if a.affiche), None)
    return _page(
        chemin=request.url.path, titre=collection.nom,
        corps=(f"<h1>{html.escape(collection.nom)}</h1>"
               f'<p class="doux">{html.escape(detail)}</p>'
               + (f'<p class="synopsis">{html.escape(description)}</p>'
                  if description else "")
               + _affiches(affiches[:NB_AFFICHES_COLLECTION])),
        description=f"Une collection de {nombre} sur SyncWatch",
        image=f"{IMAGES_TMDB}/w500{premiere}" if premiere else None)
