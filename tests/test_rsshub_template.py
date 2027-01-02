"""Check the bundled Chromium and Redis wiring without reaching a server."""
import unittest
from pathlib import Path

import yaml  # type: ignore[import-untyped]
from jinja2 import Environment, FileSystemLoader, StrictUndefined

PLAYBOOKS = Path(__file__).resolve().parents[1] / "playbooks"
TEMPLATE_DIR = PLAYBOOKS / "templates" / "rsshub"


class RsshubTemplateTest(unittest.TestCase):
    def test_bundled_browser_uses_local_launch_and_redis(self):
        env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), undefined=StrictUndefined)
        services = yaml.safe_load(env.get_template("compose.yaml.j2").render(
            rsshub_access_key="test$key", rsshub_local_port=50008,
        ))["services"]
        self.assertEqual(set(services), {"rsshub", "redis"})
        rsshub = services["rsshub"]
        self.assertEqual(rsshub["image"], "diygod/rsshub:chromium-bundled")
        self.assertEqual(rsshub["depends_on"], {"redis": {"condition": "service_healthy"}})
        self.assertIn("REDIS_URL=redis://redis:6379/", rsshub["environment"])
        self.assertIn("ACCESS_KEY=test$$key", rsshub["environment"])
        self.assertFalse(any(item.startswith("PLAYWRIGHT_") for item in rsshub["environment"]))
        self.assertEqual(rsshub["ulimits"]["core"], {"hard": 0, "soft": 0})
        self.assertEqual(rsshub["ports"], ["127.0.0.1:50008:1200"])
        self.assertNotIn("ports", services["redis"])
        self.assertEqual(rsshub["command"], "/usr/local/bin/rsshub-start")


    def test_verification_exercises_actual_browser(self):
        tasks = yaml.safe_load((PLAYBOOKS / "rsshub.yaml").read_text())[0]["tasks"]
        block = next(task for task in tasks if task["name"] == "Verify the RSSHub stack")["block"]
        smoke = next(task for task in block if task["name"] == "Verify bundled Chromium renders JavaScript")
        command = smoke["community.docker.docker_compose_v2_exec"]
        self.assertEqual(command["service"], "rsshub")
        self.assertIn("--env-file-if-exists=/app/.env", command["argv"])
        self.assertIn("chromium.launch", command["argv"][-1])
        self.assertIn("page.setContent", command["argv"][-1])
        self.assertIn("browser.close", command["argv"][-1])


if __name__ == "__main__":
    unittest.main()
