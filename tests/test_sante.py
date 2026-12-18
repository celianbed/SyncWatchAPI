# tests/test_sante.py


def test_racine(client):
    reponse = client.get("/")
    assert reponse.status_code == 200
    assert reponse.json()["documentation"] == "/docs"


def test_health_ne_touche_pas_la_base(client):
    """Render l'appelle toutes les quelques secondes et le cron toutes les
    10 min : une requête SQL ici empêchait Neon de se mettre en veille et
    consommait tout son quota de calcul gratuit."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    requetes = []

    def noter(conn, curseur, instruction, *args):
        requetes.append(instruction)

    event.listen(Engine, "before_cursor_execute", noter)
    try:
        reponse = client.get("/health")
    finally:
        event.remove(Engine, "before_cursor_execute", noter)
    assert reponse.status_code == 200
    assert reponse.json() == {"statut": "ok"}
    assert requetes == []


def test_health_base_verifie_la_base(client):
    reponse = client.get("/health/base")
    assert reponse.status_code == 200
    assert reponse.json() == {"statut": "ok", "base_de_donnees": "accessible"}
