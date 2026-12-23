"""The agents: the bricks every one of them is made of, and the border the core
calls them through.

An agent is data of the configuration package (DM-371). The core takes only
``app.agents.interface`` (what a type of an agent is and does),
``app.agents.registry`` (the one module that takes the bricks,
``app.agents.bricks``) and ``app.agents.boundary``; no module of velpay names
an agent (TZ 10.14, the fence of ``ci/check_adapter_imports.py``) but the
measurement of a form (DM-368), in a package of its own.
"""
