import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ScaffoldTest(unittest.TestCase):
    def test_contract_present(self):
        text = (ROOT / "CONTRACT.md").read_text()
        self.assertIn("Thermostat Protocol", text)
        self.assertIn("bang_bang", text)


if __name__ == "__main__":
    unittest.main()
