# core/concurrence.py — sortir le travail synchrone de la boucle asyncio
import functools
from collections.abc import Callable
from typing import Any

import anyio


async def en_thread(fonction: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Exécute `fonction` dans un thread de travail et attend son résultat.

    Les sessions SQLAlchemy sont synchrones : une requête lancée depuis une
    route `async def` bloque la boucle, donc toute l'API, pendant l'aller-retour
    vers Neon (~140 ms en prod). Une route async qui attend TMDB fait donc son
    SQL par ici. La session reste utilisée par un seul thread à la fois : la
    route attend la fin du bloc avant de continuer.
    """
    return await anyio.to_thread.run_sync(functools.partial(fonction, *args, **kwargs))
