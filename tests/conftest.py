"""Feature switches for the test suite: every test carries @pytest.mark.feature("<name>").

Which groups run is decided, in order, by --features / --skip-features, then PLE_TEST_FEATURES / PLE_SKIP_FEATURES,
then tests/features.json. A test whose feature is not listed in features.json fails loudly, so a new feature cannot be
added without its switch.
"""
import json
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(HERE, "features.json")))
KNOWN = {k for k in CONFIG if not k.startswith("_")}


def pytest_addoption(parser):
  parser.addoption("--features", default="", help="comma list: run only these feature groups")
  parser.addoption("--skip-features", default="", help="comma list: skip these feature groups")


def pytest_configure(config):
  config.addinivalue_line("markers", "feature(name): the harness feature this test belongs to")


def _split(text):
  return {x.strip() for x in (text or "").split(",") if x.strip()}


def pytest_collection_modifyitems(config, items):
  only = _split(config.getoption("--features")) or _split(os.environ.get("PLE_TEST_FEATURES"))
  skip = _split(config.getoption("--skip-features")) | _split(os.environ.get("PLE_SKIP_FEATURES"))
  unknown = (only | skip) - KNOWN
  if unknown:
    raise pytest.UsageError(f"unknown feature(s) {sorted(unknown)}; known: {sorted(KNOWN)}")
  for item in items:
    marks = [m.args[0] for m in item.iter_markers("feature")]
    if not marks:
      raise pytest.UsageError(f"{item.nodeid} has no @pytest.mark.feature")
    for f in marks:
      if f not in KNOWN:
        raise pytest.UsageError(f"{item.nodeid}: feature {f!r} is not in tests/features.json")
    off = [f for f in marks if (only and f not in only) or f in skip or (not only and not CONFIG.get(f, False))]
    if off:
      item.add_marker(pytest.mark.skip(reason=f"feature group switched off: {', '.join(off)}"))
