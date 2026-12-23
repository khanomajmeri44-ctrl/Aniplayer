"""The media service cannot regain a second maintained catalog projection."""
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("body,accepted", [
    ("return self._catalog_projection().enrich_catalog(payload)", True),
    ("return {'items': []}", False),
    ("result = dict(payload)\n        return self._catalog_projection().enrich_catalog(result)", False),
])
def test_media_projection_gate_rejects_duplicate_or_stub_owner(tmp_path, body, accepted):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = tmp_path / "backend/ab_monitor/services/media_library.py"
    source.parent.mkdir(parents=True)
    source.write_text(f"class MediaLibraryService:\n    def enrich_catalog(self, payload):\n        {body}\n")
    # Use the production gate entry point for this newly extracted boundary.
    check = checker.get("media_catalog_projection_ownership_violations", lambda _root: [])
    assert bool(check(tmp_path)) is (not accepted)
