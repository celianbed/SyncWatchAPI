# schemas/utilisateur.py
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


# lettres (accents compris), chiffres, _ . - et espace : pas de < > " ' & (injection)
MOTIF_PSEUDO = r"^[\w .\-]+$"

# Seuls avatars admis : ceux que l'app propose (DiceBear, cf. util/avatars.dart).
# Une URL libre laissait un utilisateur héberger son « avatar » chez lui et
# relever l'IP et l'heure de chaque personne affichant son profil ou ses avis.
PREFIXE_AVATAR = "https://api.dicebear.com/9.x/"


class UtilisateurCreation(BaseModel):
    adresse_mail: EmailStr
    pseudo: str = Field(min_length=3, max_length=30, pattern=MOTIF_PSEUDO)
    mot_de_passe: str = Field(min_length=8)

    @field_validator("mot_de_passe")
    @classmethod
    def verifier_limite_bcrypt(cls, v: str) -> str:
        # bcrypt refuse les mots de passe de plus de 72 octets (pas caractères :
        # les accents comptent double en UTF-8)
        if len(v.encode("utf-8")) > 72:
            raise ValueError("mot de passe trop long (limite bcrypt : 72 octets)")
        return v


class DemandeVerification(BaseModel):
    """Renvoi du mail de confirmation à une adresse donnée."""

    adresse_mail: EmailStr


class DemandeReinitialisation(BaseModel):
    """Demande d'un lien de réinitialisation de mot de passe."""

    adresse_mail: EmailStr


class ConnexionGoogle(BaseModel):
    """id_token Google (obtenu par l'app via google_sign_in) à vérifier côté API."""

    id_token: str = Field(min_length=1)


class ConnexionApple(BaseModel):
    """Jeton d'identité Sign in with Apple, + le prénom que l'app n'obtient qu'à
    la première autorisation (Apple ne le renvoie jamais ensuite)."""

    identity_token: str = Field(min_length=1)
    prenom: str | None = Field(default=None, max_length=50)
    # code d'autorisation : échangé contre un jeton de révocation (suppression de compte)
    code: str | None = Field(default=None, max_length=500)


class UtilisateurMaj(BaseModel):
    """Mise à jour partielle du profil — les champs absents restent inchangés."""

    pseudo: str | None = Field(default=None, min_length=3, max_length=30,
                               pattern=MOTIF_PSEUDO)
    # URL d'image DiceBear ; null explicite = retirer l'avatar
    avatar: str | None = Field(default=None, max_length=500)
    # profil visible sur le web par son lien
    profil_partage: bool | None = None

    @field_validator("avatar")
    @classmethod
    def verifier_avatar(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith(PREFIXE_AVATAR):
            raise ValueError("avatar non autorisé : choisis-en un parmi ceux proposés")
        return v


class UtilisateurPublic(BaseModel):
    """Profil complet — réservé à SON propriétaire (/utilisateurs/moi)."""

    model_config = ConfigDict(from_attributes=True)

    id_utilisateur: int
    adresse_mail: EmailStr
    pseudo: str
    avatar: str | None
    date_inscription: datetime
    statut_compte: str
    est_verifie: bool
    profil_partage: bool


