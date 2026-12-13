import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO_FILES = [ROOT / "index.html", ROOT / "web" / "index.html", ROOT / "web" / "thermostat.js"]


class DemoTest(unittest.TestCase):
    def test_files_exist(self):
        for path in DEMO_FILES:
            self.assertTrue(path.is_file(), f"missing {path.relative_to(ROOT)}")

    def test_no_external_urls(self):
        external = re.compile(r"https?://|//cdn|url\(\s*['\"]?//|src\s*=\s*['\"]//|href\s*=\s*['\"]//")
        for path in DEMO_FILES:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(external.search(text), f"external URL in {path.relative_to(ROOT)}")

    def test_honest_label_present(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8").lower()
        self.assertIn("in-browser simulation", html)

    def test_root_redirects_to_web(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("url=web/", html)
        self.assertIn('href="web/"', html)

    def test_all_controllers_and_scenarios_present(self):
        combined = "".join(p.read_text(encoding="utf-8") for p in DEMO_FILES[1:])
        for name in ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup"):
            self.assertIn(name, combined)
        for name in ("mild", "cold_snap", "door_open", "noisy_sensor",
                     "laggy_sensor", "setback_recovery"):
            self.assertIn(name, combined)

    def test_accessibility_hooks_present(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "thermostat.js").read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", html)
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn('type="range"', html)  # keyboard-adjustable setpoint
        self.assertIn("Loading simulation", html)


if __name__ == "__main__":
    unittest.main()
