# tests/sonde_boucle.py — repère le SQL exécuté sur la boucle asyncio
#
# Les sessions sont synchrones : une requête lancée depuis une route async
# bloque la boucle, donc toute l'API, le temps de l'aller-retour (~140 ms en
# prod). Une requête faite dans un thread de travail laisse la boucle libre.
import asyncio
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.engine import Engine


@contextmanager
def sql_sur_la_boucle():
    """Liste des instructions SQL exécutées depuis le thread de la boucle."""
    instructions: list[str] = []

    def noter(conn, curseur, instruction, *args):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # thread de travail : la boucle reste libre
        instructions.append(instruction)

    event.listen(Engine, "before_cursor_execute", noter)
    try:
        yield instructions
    finally:
        event.remove(Engine, "before_cursor_execute", noter)
