"""Serve Starknet next to Base from one process.

Agent, battle and game ids restart at 1 on every chain, so the two must never
share settings, tables or in-memory rooms. The package only uses relative
imports, so importing it a second time under another name gives a complete,
separate copy of it: its own Settings, database engine, routers and listener.
"""

import importlib
import importlib.util
import os
import sys
from pathlib import Path

NAME = "app_starknet"


def load_starknet(database_url: str):
    """The Starknet FastAPI app, configured from the same environment."""
    env = {"NETWORK": "starknet", "DATABASE_SCHEMA": "game_starknet"}
    if database_url.startswith("sqlite"):  # no schemas there: use a second file
        env["DATABASE_URL"] = f"{database_url}.starknet"
    before = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        here = Path(__file__).parent
        spec = importlib.util.spec_from_file_location(
            NAME, here / "__init__.py", submodule_search_locations=[str(here)])
        package = importlib.util.module_from_spec(spec)
        sys.modules[NAME] = package
        spec.loader.exec_module(package)
        # settings are read and cached here, while the environment says Starknet
        return importlib.import_module(f"{NAME}.main").app
    finally:
        for k, v in before.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
