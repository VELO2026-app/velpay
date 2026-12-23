"""The JSON Schema of the configuration package, exported from its models.

    python -m app.configuration.export    write the files

The files lie beside this module (``schema/``) and are the schema of record
of the package (TZ 10.5); ``tests/test_configuration.py`` holds them equal to
the export. A connection's ``params`` and secrets are each agent's own, named by
its file: here ``params`` is an object, no more.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from app.agents.registry import AGENT_FILE, SAMPLES_FILE
from app.configuration.models import Connections, PackageProfile

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"

FILES: dict[str, tuple[type[BaseModel], str]] = {
    "agent.v1.json": (AGENT_FILE, "agents/<type>.yaml of velpay-config"),
    "samples.v1.json": (SAMPLES_FILE, "agents/<type>.samples.yaml of velpay-config"),
    "connections.v1.json": (Connections, "connections.yaml of velpay-config"),
    "profile.v1.json": (PackageProfile, "profiles/<label>.yaml of velpay-config"),
}


def rendered(model: type[BaseModel], title: str) -> str:
    """The schema of ``model`` as the file holds it."""
    schema = model.model_json_schema(mode="validation")
    schema["title"] = title
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.configuration.export")
    parser.parse_args(argv)
    for name, (model, title) in FILES.items():
        (SCHEMA_DIR / name).write_text(rendered(model, title), encoding="utf-8")
        print(SCHEMA_DIR / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
