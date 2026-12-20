"""The adapter of the agent WayForPay (DM-262): its type, as the registry
reads it (``app.agents.registry``).

The methods are velpay's (``config.METHODS``), each the agent's code inside
the adapter; the host of the agent's payment page is the one Purchase with
``behavior=offline`` answers with ([P] of ``adapter``) -- the page frames it
or the product opens it, nothing else.
"""

from app.agents.interface import AgentType
from app.agents.wayforpay.adapter import (
    DROPPED_FIELDS,
    PAGE_HOST,
    PERSON_FIELDS,
    WayForPay,
)
from app.agents.wayforpay.config import METHODS, Params, Secrets

AGENT_TYPE = AgentType(
    name="wayforpay",
    params=Params,
    secrets=Secrets,
    methods=METHODS,
    external_hosts=frozenset({PAGE_HOST}),
    factory=WayForPay,
    person_fields=PERSON_FIELDS,
    dropped_fields=DROPPED_FIELDS,
)
