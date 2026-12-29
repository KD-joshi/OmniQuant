"""Tests for NSE/ISIN symbol master resolution."""

from __future__ import annotations

import unittest

from backend.symbol_master import get_symbol_master


class TestSymbolMaster(unittest.TestCase):
    def setUp(self) -> None:
        self.master = get_symbol_master()

    def test_isin_resolution_for_groww(self) -> None:
        res = self.master.resolve(
            raw="Unknown Broker Label",
            isin="INE101A01026",
            prefer_indian=True,
        )
        self.assertEqual(res["resolved"], "M&M.NS")
        self.assertEqual(res["method"], "isin")

    def test_company_name_and_aliases(self) -> None:
        m = self.master
        self.assertEqual(
            m.resolve(raw="Mahindra & Mahindra Ltd", prefer_indian=True)["resolved"],
            "M&M.NS",
        )
        self.assertEqual(m.resolve(raw="Trent Limited", prefer_indian=True)["resolved"], "TRENT.NS")
        self.assertEqual(m.resolve(raw="Zomato", prefer_indian=True)["resolved"], "ETERNAL.NS")
        self.assertEqual(
            m.resolve(raw="UltraTech Cement", prefer_indian=True)["resolved"],
            "ULTRACEMCO.NS",
        )

    def test_explicit_and_prefix_symbols(self) -> None:
        m = self.master
        self.assertEqual(m.resolve(raw="AAPL", prefer_indian=False)["resolved"], "AAPL")
        self.assertEqual(m.resolve(raw="NSE:TCS", prefer_indian=True)["resolved"], "TCS.NS")
        self.assertEqual(m.resolve(raw="BSE:INFY", prefer_indian=True)["resolved"], "INFY.BO")
        self.assertEqual(m.resolve(raw="BTC-USD", prefer_indian=False)["resolved"], "BTC-USD")


if __name__ == "__main__":
    unittest.main()
