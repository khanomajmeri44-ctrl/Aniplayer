"""Complete legacy settings regression owned by the retired qB policy batch."""
import tempfile
from pathlib import Path


def check_deprecated_qb_settings(case, mod):
    with tempfile.TemporaryDirectory() as td:
        store = mod.AppSettingsStore(Path(td) / "settings.json")
        defaults = store.public_payload()["services"]
        case.assertFalse(defaults["stalled_download_scheduler_enabled"])
        case.assertEqual(defaults["stalled_download_timeout_hours"], 6.0)
        updated = store.update_from_payload(
            {
                "services": {
                    "stalled_download_scheduler_enabled": True,
                    "stalled_download_timeout_hours": 12.5,
                }
            }
        )
        case.assertFalse(updated["services"]["stalled_download_scheduler_enabled"])
        case.assertEqual(updated["services"]["stalled_download_timeout_hours"], 6.0)
        case.assertIn("stalled_download_scheduler_enabled", updated["deprecated_fields"])
        ignored = store.update_from_payload({"services": {"stalled_download_timeout_hours": 0.1}})
        case.assertEqual(ignored["services"]["stalled_download_timeout_hours"], 6.0)
        case.assertIn("stalled_download_timeout_hours", ignored["deprecated_fields"])
