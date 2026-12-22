"""Stripe, the measurement of its embedded form alone (DM-368).

No adapter: ``STAND`` and nothing else, so no connection and no channel can
be of it. The integration (DM-372) takes this package's place.
"""

from pathlib import Path

from app.agents.interface import Stand
from app.agents.stripe.stand import COUNTRIES, SOURCES, VARIANTS, Secrets, open_form

STAND = Stand(
    name="stripe",
    secrets=Secrets,
    sources=SOURCES,
    script=(Path(__file__).parent / "mount.js").read_bytes(),
    variants=VARIANTS,
    countries=COUNTRIES,
    open=open_form,
)
