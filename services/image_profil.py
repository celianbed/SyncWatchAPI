# services/image_profil.py — l'image qui accompagne le lien d'un profil dans une
# conversation : l'avatar, le pseudo, les genres et les affiches préférées.
#
# Elle est fabriquée à la demande, et seulement pour un profil dont la page web est
# ouverte (c'est la route qui le vérifie, à chaque appel). Le cache est rangé par
# contenu : changer de préféré ou d'avatar donne une autre image, donc une autre
# adresse, et les messageries ne resservent pas l'ancienne.
import hashlib
import io
import json
import logging
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import httpx
from PIL import (Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont,
                 ImageStat)

from schemas.profil import Vitrine
from schemas.utilisateur import PREFIXE_AVATAR

journal = logging.getLogger(__name__)

POLICES = Path(__file__).resolve().parents[1] / "assets" / "polices"
AFFICHES_TMDB = "https://image.tmdb.org/t/p/w342"

# à incrémenter quand le dessin change : les adresses changent avec lui
DESSIN = 1
LARGEUR, HAUTEUR = 1200, 630  # le format large des aperçus de lien
MARGE, ECART = 70, 15
NB_AFFICHES = 5
AFFICHE = (200, 300)
AVATAR = 120
NUIT, TEXTE, TEXTE_DOUX = (13, 20, 36), (244, 245, 251), (205, 211, 223)

DELAI_S = 4.0
POIDS_MAX = 3_000_000  # octets
PIXELS_MAX = 4_000_000
# ceux de TMDB et de DiceBear. Pillow en lit des dizaines d'autres, et c'est là que
# se trouvent la plupart de ses failles
FORMATS = ("JPEG", "PNG")
NB_EN_CACHE = 48  # ~100 Ko pièce


@lru_cache(maxsize=None)
def _police(nom: str, taille: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(POLICES / nom, taille)


def affiches(vitrine: Vitrine) -> list[str]:
    """Les affiches montrées : les séries préférées, puis les films."""
    titres = vitrine.epingles.series + vitrine.epingles.films
    return [t.affiche for t in titres if t.affiche][:NB_AFFICHES]


@lru_cache(maxsize=512)
def _trace(caractere: str) -> bytes:
    vignette = Image.new("L", (64, 64))
    ImageDraw.Draw(vignette).text((4, 4), caractere, font=_police("Sora-Bold.ttf", 40),
                                  fill=255)
    return vignette.tobytes()


def _dessinable(texte: str) -> bool:
    """Un pseudo peut être en cyrillique ou en japonais, que Sora ne sait pas
    écrire : l'image montrerait des carrés vides."""
    return all(c.isspace() or _trace(c) != _trace("\uffff") for c in texte)


def version(pseudo: str, avatar: str | None, vitrine: Vitrine) -> str | None:
    """L'empreinte de ce que l'image montrerait. None : pas d'image à faire, le
    lien garde l'avatar pour aperçu."""
    chemins = affiches(vitrine)
    if not chemins or not _dessinable(pseudo):
        return None
    contenu = json.dumps([DESSIN, pseudo, avatar, vitrine.genres, chemins])
    return hashlib.sha256(contenu.encode()).hexdigest()[:12]


def _client() -> httpx.Client:
    return httpx.Client(timeout=DELAI_S)


def _telecharger(client: httpx.Client, url: str) -> Image.Image | None:
    """Une image de TMDB ou de DiceBear. None si elle ne vient pas : l'aperçu se
    fait sans elle."""
    try:
        reponse = client.get(url)
        reponse.raise_for_status()
        if len(reponse.content) > POIDS_MAX:
            raise ValueError("image trop lourde")
        image = Image.open(io.BytesIO(reponse.content), formats=FORMATS)
        if image.width * image.height > PIXELS_MAX:
            raise ValueError("image trop grande")
        return image.convert("RGBA")
    except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError):
        journal.warning("Aperçu de profil : image illisible (%s)", url, exc_info=True)
        return None


def _arrondie(image: Image.Image, taille: tuple[int, int], rayon: int) -> Image.Image:
    """Recadrée au format demandé, coins arrondis et lisses."""
    ratio = max(taille[0] / image.width, taille[1] / image.height)
    grande = image.resize((max(taille[0], round(image.width * ratio)),
                           max(taille[1], round(image.height * ratio))), Image.LANCZOS)
    x, y = (grande.width - taille[0]) // 2, (grande.height - taille[1]) // 2
    grande = grande.crop((x, y, x + taille[0], y + taille[1]))
    masque = Image.new("L", (taille[0] * 4, taille[1] * 4), 0)
    ImageDraw.Draw(masque).rounded_rectangle(
        (0, 0, masque.width - 1, masque.height - 1), radius=rayon * 4, fill=255)
    fond = Image.new("RGBA", taille, (*NUIT, 255))
    fond.alpha_composite(grande)
    fond.putalpha(masque.resize(taille, Image.LANCZOS))
    return fond


def _fond(affiche: Image.Image) -> Image.Image:
    """La lumière de l'affiche préférée sur le bleu nuit, comme dans l'app : elle
    vient d'en haut et s'éteint vers le bas. Floutée en petit, le serveur ayant
    très peu de processeur."""
    taille = (150, 79)
    lumiere = affiche.convert("RGB").resize((150, 225), Image.BILINEAR)
    lumiere = lumiere.crop((0, 20, 150, 20 + taille[1]))
    lumiere = lumiere.filter(ImageFilter.GaussianBlur(24))
    lumiere = ImageEnhance.Color(lumiere).enhance(1.6)
    # une affiche claire ne doit pas effacer le texte posé dessus
    clarte = ImageStat.Stat(lumiere.convert("L")).mean[0]
    force = min(.7, 58 / max(clarte, 1))
    masque = Image.linear_gradient("L").rotate(180).resize(taille).point(
        lambda v: round(v * force))
    fond = Image.composite(lumiere, Image.new("RGB", taille, NUIT), masque)
    return fond.resize((LARGEUR, HAUTEUR), Image.BICUBIC)


def _ecrire(dessin: ImageDraw.ImageDraw, position: tuple[int, int], texte: str, nom: str,
            taille: int, minimum: int, couleur: tuple[int, int, int]) -> None:
    """Sur une ligne : le texte rapetisse, puis se coupe."""
    place = LARGEUR - MARGE - position[0]
    while taille > minimum and dessin.textlength(texte, font=_police(nom, taille)) > place:
        taille -= 2
    police = _police(nom, taille)
    if dessin.textlength(texte, font=police) > place:
        while texte and dessin.textlength(texte + "…", font=police) > place:
            texte = texte[:-1]
        texte = texte.rstrip() + "…"
    dessin.text(position, texte, font=police, fill=couleur, anchor="lm")


def dessiner(pseudo: str, genres: list[str], avatar: Image.Image | None,
             images: list[Image.Image]) -> bytes:
    toile = _fond(images[0])
    dessin = ImageDraw.Draw(toile)

    haut = 75
    if avatar is not None:
        rond = _arrondie(avatar, (AVATAR, AVATAR), AVATAR // 2)
        toile.paste(rond, (MARGE, haut), rond)
        x = MARGE + AVATAR + 30
    else:
        x = MARGE
    milieu = haut + AVATAR // 2
    _ecrire(dessin, (x, milieu - 22 if genres else milieu), pseudo,
            "Sora-Bold.ttf", 60, 34, TEXTE)
    if genres:
        _ecrire(dessin, (x, milieu + 34), " · ".join(genres),
                "Inter-Regular.ttf", 32, 24, TEXTE_DOUX)

    for rang, image in enumerate(images):
        carte = _arrondie(image, AFFICHE, 16)
        toile.paste(carte, (MARGE + rang * (AFFICHE[0] + ECART), 250), carte)

    sortie = io.BytesIO()
    toile.save(sortie, "JPEG", quality=86, optimize=True)
    return sortie.getvalue()


_en_cache: OrderedDict[str, bytes] = OrderedDict()
_verrou = threading.Lock()


def fabriquer(pseudo: str, avatar: str | None, vitrine: Vitrine) -> bytes | None:
    """Le JPEG de l'aperçu. None s'il n'y en a pas à faire, ou si aucune affiche
    n'a pu être téléchargée."""
    cle = version(pseudo, avatar, vitrine)
    if cle is None:
        return None
    with _verrou:
        if cle in _en_cache:
            _en_cache.move_to_end(cle)
            return _en_cache[cle]

    # l'API n'appelle que ces deux adresses, quoi que contienne la base
    urls = [avatar if avatar and avatar.startswith(PREFIXE_AVATAR) else None]
    urls += [AFFICHES_TMDB + chemin for chemin in affiches(vitrine)]
    with (_client() as client,
          ThreadPoolExecutor(len(urls)) as fils):
        portrait, *images = fils.map(
            lambda url: _telecharger(client, url) if url else None, urls)
    recues = [i for i in images if i is not None]
    if not recues:
        return None
    jpeg = dessiner(pseudo, vitrine.genres, portrait, recues)
    # une image incomplète se refait au prochain appel
    if len(recues) == len(images) and (portrait is not None or urls[0] is None):
        with _verrou:
            _en_cache[cle] = jpeg
            while len(_en_cache) > NB_EN_CACHE:
                _en_cache.popitem(last=False)
    return jpeg
