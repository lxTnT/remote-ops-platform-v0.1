"""Load the exact stdlib-only application parsers shipped beside host tools."""

import importlib.util
import sys
from pathlib import Path


def _load(name):
    path = Path(__file__).with_name(name + ".py")
    if not path.is_file():
        path = Path(__file__).resolve().parents[2] / "backend" / "app" / (name + ".py")
    key = "_remoteops_c2_" + name
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)
    return sys.modules[key]


source = _load("registration_source")
catalog = _load("catalog_inventory")
