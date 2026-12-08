"""The agents' adapters: one package per agent right under this one.

The core takes only ``app.agents.interface`` (what an adapter declares) and
``app.agents.registry`` (the one module that finds them); no module of the
core names an adapter (TZ 10.14, the fence of ``ci/check_adapter_imports.py``).
"""
