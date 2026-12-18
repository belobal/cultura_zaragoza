"""
Zaragoza city scrapers package.

`fetchers()` returns callables used by the city aggregator.
`get_events()` runs them in parallel (thin wrapper) — full merge/dedupe
lives in the city service layer.
"""

from __future__ import annotations

from typing import Callable, List


def fetchers() -> List[Callable[[], list]]:
    from scraper.zaragoza.aragonenvivo import get_events as get_aragonenvivo_events
    from scraper.zaragoza.belushi import get_events as get_belushi_events
    from scraper.zaragoza.bomboyplatillo import get_events as get_bomboyplatillo_events
    from scraper.zaragoza.centros_civicos import get_events as get_centros_civicos_events
    from scraper.zaragoza.conciertos_club import get_events as get_conciertos_club_events
    from scraper.zaragoza.corazon_verde import get_events as get_corazon_verde_events
    from scraper.zaragoza.creedence import get_events as get_creedence_events
    from scraper.zaragoza.elcrapula import get_events as get_elcrapula_events
    from scraper.zaragoza.eventos_curados import get_events as get_eventos_curados_events
    from scraper.zaragoza.fiestas_pilar import get_events as get_fiestas_pilar_events
    from scraper.zaragoza.foodtrucks import get_events as get_foodtrucks_events
    from scraper.zaragoza.ibercaja_teatro_principal import (
        get_events as get_ibercaja_teatro_principal_events,
    )
    from scraper.zaragoza.jardin_de_las_artes import get_events as get_jardin_de_las_artes_events
    from scraper.zaragoza.la_campana_underground import (
        get_events as get_la_campana_underground_events,
    )
    from scraper.zaragoza.lalata import get_events as get_lata_events
    from scraper.zaragoza.rockandbluescafe import get_events as get_rock_events
    from scraper.zaragoza.sala_oasis import get_events as get_sala_oasis_events
    from scraper.zaragoza.sotano_magico import get_events as get_sotano_magico_events
    from scraper.zaragoza.teatro_esquinas import get_events as get_teatro_esquinas_events
    from scraper.zaragoza.zaragoza_cultura import get_events as get_zaragoza_events

    # Order matters for first-wins dedupe in the aggregator.
    return [
        get_rock_events,
        get_lata_events,
        get_sala_oasis_events,
        get_la_campana_underground_events,
        get_corazon_verde_events,
        get_eventos_curados_events,
        get_elcrapula_events,
        get_zaragoza_events,
        get_creedence_events,
        get_ibercaja_teatro_principal_events,
        get_belushi_events,
        get_teatro_esquinas_events,
        get_centros_civicos_events,
        get_conciertos_club_events,
        get_aragonenvivo_events,
        get_bomboyplatillo_events,
        get_foodtrucks_events,
        get_jardin_de_las_artes_events,
        get_fiestas_pilar_events,
        get_sotano_magico_events,
    ]


def get_events() -> list:
    """Fetch all Zaragoza sources sequentially (fallback / tests). Prefer parallel loader."""
    out: list = []
    for fn in fetchers():
        try:
            part = fn()
            if isinstance(part, list):
                out.extend(part)
        except Exception:
            continue
    return out
