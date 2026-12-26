"""Technical indicator and multi-factor scoring tests for backend/scanner.py."""

from __future__ import annotations

import math
import unittest

import numpy as np
import pandas as pd

from backend.scanner import (
    _compute_ticker_metrics,
    calculate_adx,
    calculate_atr,
    calculate_bollinger_bands,
    calculate_hv_percentile,
    calculate_rsi,
    score_technical_regime,
)


class TestScanner(unittest.TestCase):
    def test_wilder_rsi_edge_cases(self) -> None:
        up = pd.Series([100.0 + i for i in range(30)])
        down = pd.Series([130.0 - i for i in range(30)])
        flat = pd.Series([100.0] * 30)

        self.assertAlmostEqual(float(calculate_rsi(up).iloc[-1]), 100.0)
        self.assertAlmostEqual(float(calculate_rsi(down).iloc[-1]), 0.0)
        self.assertAlmostEqual(float(calculate_rsi(flat).iloc[-1]), 50.0)

    def test_1_month_return_uses_21_intervals(self) -> None:
        idx = pd.bdate_range("2025-01-01", periods=60)
        closes = np.full(60, 100.0)
        closes[-22] = 100.0
        closes[-21] = 105.0  # If buggy iloc[-21] were used, return would be 0.0 instead of +10%
        closes[-1] = 110.0
        df = pd.DataFrame({
            "Open": closes,
            "High": closes * 1.01,
            "Low": closes * 0.99,
            "Close": closes,
            "Volume": np.full(60, 1_000_000.0),
        }, index=idx)
        metrics = _compute_ticker_metrics("TEST", "TEST", "USD", df, None, None, [])
        self.assertAlmostEqual(metrics["1_month_return"], 0.10, places=6)
        self.assertTrue(math.isfinite(metrics["rsi_14"]))
        self.assertTrue(math.isfinite(metrics["atr_14"]))
        self.assertTrue(math.isfinite(metrics["adx_14"]))

    def test_advanced_indicators_and_regime_score(self) -> None:
        rng = np.random.default_rng(12)
        idx = pd.bdate_range("2024-01-01", periods=260)
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.002, 0.015, size=260)))
        df = pd.DataFrame({
            "Open": close * 0.998,
            "High": close * 1.012,
            "Low": close * 0.988,
            "Close": close,
            "Volume": rng.uniform(500_000, 1_500_000, size=260),
        }, index=idx)
        bb = calculate_bollinger_bands(df["Close"])
        self.assertGreater(bb["upper"], bb["lower"])
        self.assertGreater(calculate_atr(df), 0.0)
        self.assertTrue(0.0 <= calculate_adx(df) <= 100.0)
        hv_pct = calculate_hv_percentile(df["Close"].pct_change().dropna())
        self.assertTrue(0.0 <= hv_pct <= 100.0)

        sc = score_technical_regime({
            "current_price": 150.0,
            "sma_20": 145.0,
            "sma_50": 135.0,
            "rsi_14": 42.0,
            "macd_hist": 1.2,
            "bb_pct_b": 0.4,
            "adx_14": 30.0,
            "volume_zscore": 1.5,
            "1_month_return": 0.08,
            "hv_percentile": 45.0,
        })
        self.assertEqual(sc["regime_label"], "Bullish Momentum")
        self.assertGreaterEqual(sc["composite_score"], 35.0)


if __name__ == "__main__":
    unittest.main()
