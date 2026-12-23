"""The bricks: the code every agent described by data is made of (DM-371,
TZ 10.1).

An agent is data plus these bricks. What is the agent's own -- names of
fields, the order of the fields of a signature, statuses and codes with their
outcomes, addresses, the version of its API, languages, methods -- is a file
of the configuration package, ``agents/<type>.yaml`` (``form.AgentFile``);
the code here names no agent. The data chooses a brick by its ``kind``, a
closed list, and gives it values; there is no condition, template or
expression in it: a string is a string, never evaluated.

The bricks (the reconnaissance of DM-336):

1. the signature -- ``form.Signature``, ``signature.sign``;
2. a request -- ``form.Create``, ``form.Status``: a form or JSON, its fields
   each of a source of a closed list;
3. an amount -- ``form.Amount``, ``money``: a decimal or whole minor units;
4. the reply to a callback -- ``form.Reply``: signed JSON or an empty 2xx;
5. "not found" -- ``form.NotFound``: by a field of the answer or by the HTTP
   status;
6. the outcome -- ``form.Outcomes``: rows of exact values of fields, nested
   ones too, the first row that matches.

To the fence of imports this package is an adapter: it takes the interface
alone and its own modules; the registry is the one module that takes it.
"""
