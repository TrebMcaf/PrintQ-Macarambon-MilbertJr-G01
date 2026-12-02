import re
from pathlib import Path

from django.test import SimpleTestCase

from orders.scan import parse_code

SCRIPT = Path(__file__).resolve().parents[2] / "static" / "js" / "scan.js"


class ScannerScriptTests(SimpleTestCase):
    def test_scanner_script_uses_the_same_rule_as_the_server(self):
        """The camera page checks QR codes live with its own copy of the tracking-code rule: keep them equal."""
        pattern = re.search(r"var CODE_RE = /(.+)/i;", SCRIPT.read_text(encoding="utf-8")).group(1)
        rule = re.compile(pattern, re.IGNORECASE)
        samples = [
            "PQ-2026-0001", "pq-2026-0001", "  PQ-2026-0001  ", "https://shop.example/orders/track/?code=PQ-2026-0042",
            "XPQ-2026-0001", "PQ-2026-00012", "PQ-2026-001", "PQ2026-0001", "https://example.com", "hello", "",
            "PQ-2026-0001PQ-2026-0002", "order PQ-2026-0007 ready",
        ]
        for text in samples:
            with self.subTest(text=text):
                match = rule.search(text[:500])
                self.assertEqual(match.group(2).upper() if match else None, parse_code(text))
