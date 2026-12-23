# api/legal.py — pages publiques exigées par la loi, l'App Store et Google Play :
# mentions légales, politique de confidentialité, suppression du compte.
import html

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from core.config import settings
from core.gabarits import rendre

router = APIRouter()

# Date de dernière révision des textes eux-mêmes : à remonter à la main dès qu'on
# touche au fond, jamais automatiquement (sinon elle mentirait à chaque déploiement).
MAJ = "23 décembre 2026"

# Un champ d'identité oublié doit crever les yeux sur la page plutôt que de laisser
# un blanc : une mention légale incomplète est un manquement, pas un détail.
MANQUANT = "(à compléter)"


def _identite() -> dict[str, str]:
    """Valeurs échappées : elles viennent de l'environnement, donc d'une source de
    confiance, mais string.Template n'échappe rien et l'échappement est gratuit."""
    champs = {
        "editeur_nom": settings.EDITEUR_NOM,
        "contact": settings.CONTACT_EMAIL,
        "hebergeur": settings.HEBERGEUR,
        "hebergeur_adresse": settings.HEBERGEUR_ADRESSE,
        "hebergeur_lieu": settings.HEBERGEUR_LIEU,
        "hebergeur_bdd": settings.HEBERGEUR_BDD,
        "hebergeur_bdd_adresse": settings.HEBERGEUR_BDD_ADRESSE,
        "hebergeur_bdd_lieu": settings.HEBERGEUR_BDD_LIEU,
    }
    return {cle: html.escape(valeur) if valeur else MANQUANT
            for cle, valeur in champs.items()}


def _page(gabarit: str, titre: str) -> HTMLResponse:
    """Rend le corps du document, puis l'enveloppe dans la mise en page commune."""
    return HTMLResponse(rendre("page_legale.html", titre=titre, maj=MAJ,
                               contenu=rendre(gabarit, **_identite())))


@router.get("/mentions-legales", response_class=HTMLResponse)
def mentions_legales():
    return _page("mentions_legales.html", "Mentions légales")


@router.get("/confidentialite", response_class=HTMLResponse)
def confidentialite():
    return _page("confidentialite.html", "Politique de confidentialité")


@router.get("/supprimer-mon-compte", response_class=HTMLResponse)
def suppression_du_compte():
    """Google Play demande une page qui permette de faire supprimer son compte
    sans réinstaller l'app. Son adresse figure sur la fiche : ne pas la changer."""
    return _page("suppression_compte.html", "Supprimer votre compte SyncWatch")
