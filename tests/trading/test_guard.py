"""The paper-only lock: no live endpoint, no look-alike, no live key."""
import unittest

from trading.guard import LiveTradingBlocked, assert_paper


class Guard(unittest.TestCase):
    def test_paper_endpoint_and_key_accepted(self):
        self.assertEqual(assert_paper("https://paper-api.alpaca.markets", "PKTEST"), "https://paper-api.alpaca.markets")
        assert_paper("https://paper-api.alpaca.markets/v2")

    def test_live_and_lookalike_endpoints_refused(self):
        for url in ["https://api.alpaca.markets", "http://paper-api.alpaca.markets",
                    "https://paper-api.alpaca.markets.evil.example", "https://user@paper-api.alpaca.markets",
                    "https://paper-api.alpaca.markets:8443", "", None]:
            with self.subTest(url):
                with self.assertRaises(LiveTradingBlocked):
                    assert_paper(url)

    def test_live_key_refused(self):
        with self.assertRaises(LiveTradingBlocked):
            assert_paper("https://paper-api.alpaca.markets", "AKLIVEKEY")
