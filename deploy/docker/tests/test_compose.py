"""Exercise resolved Compose values, including paths with spaces and existing installs."""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

DOCKER = Path(__file__).resolve().parents[1]


def services(**options):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "ANIPLAYER_"))}
    result = subprocess.run(
        ["docker", "compose", "--env-file", os.devnull, "-f", str(DOCKER / "docker-compose.yml"),
         "config", "--format", "json"],
        check=True, text=True, capture_output=True, env={**env, **options},
    )
    return json.loads(result.stdout)["services"]


@unittest.skipUnless(shutil.which("docker"), "Compose CLI required")
class ComposeTest(unittest.TestCase):
    def test_bootstrap_not_exposed_to_network_and_media_read_only(self):
        config = services()
        published = config["web"]["ports"]
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0].get("host_ip"), "127.0.0.1")
        self.assertEqual(published[0]["published"], "7894")
        for service in config.values():
            media = next(m for m in service["volumes"] if m["target"] == "/media")
            self.assertTrue(media.get("read_only"))
            self.assertEqual(media["source"], str(DOCKER / "media"))

    def test_port_binding_and_custom_mount_apply_to_both_processes(self):
        config = services(ANIPLAYER_PORT="18945", ANIPLAYER_BIND="127.0.0.2",
                          ANIPLAYER_MEDIA="/srv/media library", ANIPLAYER_MEDIA_READ_ONLY="false",
                          ANIPLAYER_HTTPS="1")
        port = config["web"]["ports"][0]
        self.assertEqual((port.get("host_ip"), port["published"], port["target"]), ("127.0.0.2", "18945", 7894))
        for service in config.values():
            media = next(m for m in service["volumes"] if m["target"] == "/media")
            self.assertEqual(media["source"], "/srv/media library")
            self.assertFalse(media.get("read_only"))
            self.assertFalse(media.get("bind", {}).get("create_host_path"))
            self.assertEqual(service["environment"]["AB_MONITOR_PUBLIC_HTTPS"], "1")

    def test_worker_can_start_before_web_readiness_and_shares_state(self):
        web, worker = (services(ANIPLAYER_IMAGE="local/ani:sample")[k] for k in ("web", "worker"))
        self.assertEqual(worker["depends_on"]["web"]["condition"], "service_started")
        self.assertEqual(worker.get("network_mode"), "service:web")
        self.assertNotIn("ports", worker)
        self.assertEqual(web["volumes"], worker["volumes"])
        for service in (web, worker):
            self.assertEqual(service["image"], "local/ani:sample")
            self.assertIn("test", service["healthcheck"])
            mounts = {v["target"]: v["source"] for v in service["volumes"]}
            self.assertEqual(mounts["/app/data"], "app-data")
            self.assertIn("/app/static/media-covers", mounts)
            self.assertIn("/app/static/fonts/ui", mounts)

    def test_build_context_preserves_typechecked_contract_without_private_docs(self):
        allow = (DOCKER / "Dockerfile.dockerignore").read_text().splitlines()
        recipe = (DOCKER / "Dockerfile").read_text()
        contract = "docs/contracts/i18n-protocol.json"
        self.assertIn("!" + contract, allow)
        self.assertNotIn("!docs/**", allow)
        self.assertIn(f"COPY {contract} /build/{contract}", recipe)
        self.assertLess(recipe.index(f"COPY {contract}"), recipe.index("RUN npm run build"))
