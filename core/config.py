# core/config.py
import re
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Sentinelle : clé de signature non configurée (l'app refuse de démarrer avec, cf. main.py)
SECRET_KEY_PAR_DEFAUT = "dev-uniquement-a-remplacer"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # .env à la racine du dépôt, quel que soit le répertoire d'exécution
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
    )

    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/syncwatch"
    # Connexion directe (non-poolée) réservée aux migrations Alembic.
    # Vide = réutiliser DATABASE_URL (cas local/CI, où il n'y a pas de pooler).
    DATABASE_URL_DIRECT: str = ""

    @field_validator("DATABASE_URL")
    @classmethod
    def normaliser_schema_postgres(cls, v: str) -> str:
        # certains hébergeurs fournissent "postgres://", refusé par SQLAlchemy 2
        if v.startswith("postgres://"):
            return v.replace("postgres://", "postgresql://", 1)
        return v

    # JWT — SECRET_KEY à définir dans .env, jamais committée.
    # Si elle reste à la valeur par défaut, l'application refuse de démarrer (voir main.py).
    SECRET_KEY: str = SECRET_KEY_PAR_DEFAUT
    ALGORITHME_JWT: str = "HS256"
    
    DUREE_JETON_MINUTES: int = 60 * 24 * 7  # 7 jours : app mobile, pas de refresh token pour l'instant

    # Documentation interactive : pratique en dev, à couper en prod (DOCS_ACTIVES=false
    # sur Render) pour ne pas exposer publiquement le schéma complet de l'API.
    DOCS_ACTIVES: bool = True

    # TMDB — jeton d'accès en lecture (v4) à définir dans .env
    TMDB_API_TOKEN: str = ""
    TMDB_URL_BASE: str = "https://api.themoviedb.org/3"
    TMDB_LANGUE: str = "fr-FR"
    DUREE_CACHE_HEURES: int = 24  # fraîcheur du cache catalogue

    # YouTube Data API v3 (optionnel) — filtre les bandes-annonces non intégrables
    # du feed « extraits ». Vide = pas de filtrage (le repli côté app couvre alors).
    YOUTUBE_API_KEY: str = ""

    # Cache partagé (Redis). Vide = cache désactivé : l'application fonctionne
    # normalement, chaque appel recalcule. C'est le cas en test et en local.
    REDIS_URL: str = ""

    # Limitation de débit (anti brute-force / email bombing) — False dans les tests
    RATE_LIMIT_ACTIF: bool = True
    # Nombre de proxys de confiance devant l'app, qui ajoutent chacun une entrée à
    # X-Forwarded-For (cf. core/limitation.ip_client). 0 = accès direct (local).
    # Render : 2 (Cloudflare puis le proxy Render).
    NB_PROXIES_DE_CONFIANCE: int = 0

    # Push FCM (Android) : JSON du compte de service Firebase. Vide = pas de push (mode journal).
    FIREBASE_CREDENTIALS_JSON: str = ""

    # Connexion Google : ID du client OAuth « Web » (audience du id_token à vérifier).
    GOOGLE_CLIENT_ID: str = ""

    # Sign in with Apple : identifiant du bundle iOS (audience du jeton à vérifier).
    # Vide = connexion Apple désactivée (503).
    APPLE_BUNDLE_ID: str = ""
    # Clé « Sign in with Apple » (Apple Developer › Keys) : sert uniquement à révoquer
    # l'accès quand un compte est supprimé. Vide = pas de révocation (la suppression
    # du compte marche quand même, seule la révocation chez Apple est sautée).
    APPLE_TEAM_ID: str = ""
    APPLE_KEY_ID: str = ""
    APPLE_PRIVATE_KEY: str = ""  # contenu du .p8, sauts de ligne compris

    @field_validator("APPLE_PRIVATE_KEY")
    @classmethod
    def restaurer_sauts_de_ligne(cls, v: str) -> str:
        # une variable d'environnement tient sur une ligne : la clé .p8 y est collée
        # avec des \n littéraux, que le format PEM exige de retrouver en vrais sauts.
        return v.replace("\\n", "\n")

    # Pages légales publiques (/mentions-legales, /confidentialite). SyncWatch est
    # édité à titre non professionnel : la loi (LCEN, article 1-1, II) dispense alors
    # de publier l'adresse de l'éditeur, à condition de donner celle de l'hébergeur.
    # Si l'app rapporte un jour de l'argent, adresse et SIRET redeviennent dus.
    # Le nom et le contact, eux, restent : le RGPD exige de dire qui traite les
    # données. Ils vivent dans l'environnement, étant des données personnelles.
    EDITEUR_NOM: str = ""
    CONTACT_EMAIL: str = ""  # reçoit aussi les alertes de signalement
    # Hébergeurs, tels qu'ils se présentent dans leurs conditions. Les deux sociétés
    # sont hors de l'Union européenne, ce que la politique annonce. Neon appartient
    # à Databricks, qui est la société du contrat.
    # LIEU = où tournent les serveurs, à ne pas confondre avec le siège : la base et
    # l'API sont à Francfort. À changer si l'une des deux déménage.
    HEBERGEUR: str = "Render Services, Inc."
    HEBERGEUR_ADRESSE: str = (
        "525 Brannan Street, Suite 300, San Francisco, CA 94107, États-Unis")
    HEBERGEUR_LIEU: str = "à Francfort, en Allemagne"
    HEBERGEUR_BDD: str = "Databricks, Inc. (Neon)"
    HEBERGEUR_BDD_ADRESSE: str = (
        "One Sansome Street, Suite 2900, San Francisco, CA 94104, États-Unis")
    HEBERGEUR_BDD_LIEU: str = "à Francfort, en Allemagne"

    # Suivi d'erreurs Sentry (vide = désactivé). DSN à définir en prod.
    SENTRY_DSN: str = ""
    SENTRY_ENV: str = "production"

    # Secret exigé par /taches/* (déclenchement par un cron externe en prod)
    CRON_SECRET: str = ""

    # Adresse publique du site (https://syncwatch.fr en prod), sans « / » final :
    # liens des mails et liens de partage. S'appelait URL_BASE_API, nom trompeur
    # puisque l'app, elle, parle à api.syncwatch.fr ; l'ancien nom reste lu.
    URL_PUBLIQUE: str = Field(
        default="http://localhost:8000",
        validation_alias=AliasChoices("URL_PUBLIQUE", "URL_BASE_API"))

    # App Android. Vides tant qu'elle n'est pas publiée.
    # Adresse de la fiche Google Play : fait apparaître son bouton sur les pages web.
    URL_PLAY_STORE: str = ""
    # Empreintes SHA-256 des clés qui signent l'app, séparées par des virgules. Celle
    # de Google Play est dans la Play Console (Intégrité de l'app › Signature) : sans
    # elle, les liens partagés s'ouvrent dans le navigateur. Rien de secret ici.
    EMPREINTES_ANDROID: str = ""

    @field_validator("EMPREINTES_ANDROID")
    @classmethod
    def verifier_empreintes(cls, v: str) -> str:
        # une empreinte mal collée casserait les liens sans aucune erreur
        for empreinte in filter(None, (e.strip() for e in v.split(","))):
            if not re.fullmatch(r"([0-9A-F]{2}:){31}[0-9A-F]{2}", empreinte):
                raise ValueError("EMPREINTES_ANDROID : une empreinte SHA-256 fait "
                                 "32 paires en majuscules, séparées par « : »")
        return v

    # Vérification d'adresse mail
    DUREE_JETON_VERIF_HEURES: int = 48
    DUREE_JETON_RESET_MINUTES: int = 30  # lien « mot de passe oublié » : court par sécurité
    MAIL_EXPEDITEUR: str = "no-reply@syncwatch.app"  # « From » des mails (validé chez Brevo)

    # Envoi via l'API HTTP de Brevo (port 443) — recommandé sur Render/PaaS qui filtrent le SMTP.
    # Prioritaire sur le SMTP si renseigné. Clé « xkeysib-… » (SMTP & API → API Keys).
    BREVO_API_KEY: str = ""

    # SMTP — repli / dev local. Laissé vide : les mails sont alors seulement journalisés.
    SMTP_HOTE: str = ""
    SMTP_PORT: int = 587
    SMTP_UTILISATEUR: str = ""
    SMTP_MOT_DE_PASSE: str = ""
    SMTP_TLS: bool = True  # STARTTLS


settings = Settings()
