# OmniQuant v2.0

A quantitative suite for portfolio risk modeling, derivatives pricing, and technical market screening — decoupled into fast deterministic math endpoints and optional AI narration.

**Live Deployment:** [https://omni-quant-analyst.vercel.app/](https://omni-quant-analyst.vercel.app/)

## Core Modules

### 1. Portfolio Risk (`#/risk`)
- Vectorized **Monte Carlo simulation** on adjusted-close **log-returns** with **Ledoit-Wolf covariance shrinkage**, nearest-PSD Cholesky fallback, **antithetic variates**, and reproducible random seeds.
- Three return models: **Log-Normal GBM**, **Multivariate Student-t** (fat tails), and **Historical Block Bootstrap**.
- Three drift assumptions (`shrinkage`, `historical`, `risk_free`) and portfolio construction modes (`buy_and_hold`, `rebalanced_monthly`, `rebalanced_daily`).
- Clear separation of **VaR Loss** ($V_0 - Q_\alpha(V_T)$) vs **Projected Floor Value** ($Q_\alpha(V_T)$), plus **CVaR / Expected Shortfall**, **Median vs Mean**, **Probability of Loss**, **Sharpe / Sortino**, **Expected Max Drawdown**, **Exact Euler Component CVaR**, **Correlation Matrix Heatmap**, and **Volatility-Scaled Historical Stress Tests**.
- Mixed-currency normalization (`USD`/`INR` via `USDINR=X`) and holiday/calendar alignment (252 equity days vs 365 crypto days).
- Upgraded broker CSV import (**Zerodha Kite**, **Groww** with ISIN resolution, **Standard CSV**) weighted by **current market value** with duplicate aggregation.

### 2. Options Pricing (`#/options`)
- **Black-Scholes-Merton** with continuous dividend yield `q` and region-aware risk-free rate `r` (`USD` / `INR` editable).
- **CRR Binomial American pricing** with early-exercise premium and auto-detection (US single-stock = American; NSE/index = European).
- **1st- & 2nd-order Greeks**: Delta, Gamma, Theta, Vega, **Rho**, **Vanna**, **Vomma**, and **Charm**, plus **Probability of Profit** and exact breakevens.
- **Implied Volatility Solver** (Brent's method with no-arbitrage bounds check), **Live Option Chain** loader, **Net P&L vs Option Value** toggle, and **Multi-Leg Strategy Builder** (Iron Condor, Bull Call Spread, Bear Put Spread, Straddle, Strangle, Covered Call).

### 3. Market Screener (`#/scanner`)
- Parallel market-data fetching via `MarketDataProvider` (zero slow `.info` calls) with TTL caching (in-memory locally, optional Upstash Redis REST in production).
- **Wilder's RSI(14)**, MACD/Signal/Histogram, SMA(20/50), **ATR(14)**, **Bollinger Bands (%B & bandwidth)**, **ADX(14)**, **Volume Z-score**, **52W High/Low distance**, **Beta vs `^NSEI`/`SPY`**, **HV Percentile (20d vs 252d)**, and **earnings proximity IV-crush alerts**.
- Transparent **multi-factor regime scorecard** using educational non-advisory classifications instead of imperative Buy/Sell calls.

## Tech Stack
- **Backend:** Python 3.12, FastAPI, Pydantic v2, NumPy, Pandas, SciPy, yfinance, httpx
- **AI Narration (Optional):** `google-genai` SDK (`gemini-helium` → `gemini-4-hydrogen`) → Groq (`openai/gpt-oss-20b`) → deterministic algorithmic engine
- **Frontend:** Zero-build ES6 modular JavaScript (`frontend/js/`), Chart.js (pinned v4.4.4), strict DOM-safe rendering (no unsafe `innerHTML`), CSP headers
- **Packaging & Deployment:** `pyproject.toml`, Vercel (`vercel.json` modern rewrites + headers), Docker / `docker-compose.yml`, GitHub Actions CI

## Local Setup

1. **Create a Python 3.12 virtual environment and install dependencies:**
   ```bash
   python3.12 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
   For development (tests, lint, type checks):
   ```bash
   pip install -e ".[dev]"
   ```

2. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   All numeric engines work without LLM keys. Add `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) and/or `GROQ_API_KEY` to enable AI narration.

3. **Run the server (serves both API and frontend):**
   ```bash
   uvicorn backend.main:app --reload --port 8001
   ```
   Open `http://localhost:8001`. Interactive API docs are available at `http://localhost:8001/api/docs`.

4. **Run with Docker:**
   ```bash
   docker compose up --build
   ```

## API Endpoints
- `POST /api/simulate` — Deterministic Monte Carlo risk analytics
- `POST /api/advise` & `POST /api/advise/stream` — Decoupled AI risk narration (JSON & SSE)
- `POST /api/options` — BSM / CRR American pricing, 1st/2nd-order Greeks, Net P&L curves
- `POST /api/options/iv` — Brent implied volatility solver
- `POST /api/options/strategy` — Multi-leg strategy payoff & Greeks
- `GET /api/options/chain/{ticker}` — Live option chain snapshot
- `POST /api/trade_ideas` — Parallel technical screener + multi-factor scorecard
- `POST /api/trade_ideas/narrate` — Decoupled AI narration for scan metrics
- `POST /api/symbols/resolve` — NSE ISIN/company-name symbol resolver
- `GET /api/health`, `GET /api/ready`, `GET/HEAD /api/ping` — Observability & uptime probes

## Testing
```bash
pytest
```
(Or with stdlib runner: `python3.12 -m unittest discover -s tests -v`)

## Directory Notes
- Historical foundational learning scripts (`estimate_pi.py`, `craps_sim.py`, `PLAN.md`) were moved to `examples/foundations/`.
- If tracked in git previously, untrack stale bytecode with `git rm -r --cached backend/__pycache__`.

---
*Educational quantitative analysis based on historical data and theoretical models — not personalized investment advice.*
