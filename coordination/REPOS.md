# The 20 adopted repositories (MY-AI Trading Pro)

The owner shared this list on 2026-12-22, as adopted by ChatGPT, for study and development.
Every agent works from this file. Use rule: **a library earns its place only through
a measured result** (net profit after costs, out of sample, recorded in
`trading/trials.json`). Installing it is not progress.

Licences and versions are from PyPI, read 2026-12-22. "Unverified" means it was not
checked here: the session can read only this project's repository on GitHub.
Running cost is for this project: GitHub Actions (free minutes) and the free Alpaca paper data plan.

## Data sources

| # | Repository | What it gives | Licence | Running cost | Fit and plan |
|---|---|---|---|---|---|
| 1 | [pandas-dev/pandas](https://github.com/pandas-dev/pandas) | DataFrames, time-series resampling | BSD-3 (3.1.2) | free | **Yes:** the ML pipeline (features, walk-forward splits). The engine stays stdlib so its tests stay fast. |
| 2 | [binance/binance-public-data](https://github.com/binance/binance-public-data) | Free historical crypto klines, trades, **aggTrades with the aggressor side** | unverified | free (download) | **Order-flow research:** the only free source on this list with real buyer/seller-initiated volume. Binance blocks US addresses (GitHub runners are in the US), so data.binance.vision downloads must be tested from Actions. Crypto, not our equities: for studying order-flow signals, not for trading QQQ. |
| 3 | [coinbase/coinbase-advanced-py](https://github.com/coinbase/coinbase-advanced-py) | Coinbase Advanced Trade API (public market data; trading needs an account) | Apache-2.0 (1.8.4) | free for data | Low: a second crypto data source. **No trading through it** (real exchange). |
| 4 | [FinanceData/FinanceDataReader](https://github.com/FinanceData/FinanceDataReader) | Daily prices (KRX, US, FX, indices) | MIT (0.9.208) | free | Low: daily data only, and our edge question is intraday. Possibly for daily regime features (VIX and so on). |
| 5 | [bybit-exchange/pybit](https://github.com/bybit-exchange/pybit) | Bybit API (data, trading, testnet) | MIT (5.18.0) | free | Low: Bybit restricts US users and addresses. Data only, if reachable from Actions. **No trading.** |

## Research and analysis

| # | Repository | What it gives | Licence | Running cost | Fit and plan |
|---|---|---|---|---|---|
| 6 | [scipy/scipy](https://github.com/scipy/scipy) | Statistics, tests, optimisation | BSD (1.18.1) | free | **Yes, first:** significance of each result (bootstrap and t-tests on per-trade returns), the multiple-testing correction behind the deflated Sharpe, and the ML probability calibration. |
| 7 | [domokane/FinancePy](https://github.com/domokane/FinancePy) | Derivatives and fixed-income pricing | **GPL-3.0** (1.1.3) | free | Low: options and bonds pricing; we trade ETFs intraday. GPL: never vendor its code; run it as a separate tool if ever needed. |
| 8 | [peerchemist/finta](https://github.com/peerchemist/finta) | ~80 technical indicators on pandas | LGPL-3.0 (1.3) | free | **Medium:** a ready feature library for the ML baseline (RSI, MACD, Bollinger, VWAP and others), counted as one feature set per trial. |
| 9 | [UFund-Me/Qbot](https://github.com/UFund-Me/Qbot) | An all-in-one quant platform (China A-shares focus, GUI) | unverified (not on PyPI) | free | Low: a source of strategy ideas to read, not a dependency. Too broad to import. |
| 10 | [blue-yonder/tsfresh](https://github.com/blue-yonder/tsfresh) | Hundreds of automatic time-series features, with relevance filtering | MIT (0.22.0) | free (CPU-heavy) | **Medium, with care:** feature selection must run inside each training window only, or the test set leaks into it. One trial per configuration. |

## Machine learning and forecasting

| # | Repository | What it gives | Licence | Running cost | Fit and plan |
|---|---|---|---|---|---|
| 11 | [catboost/catboost](https://github.com/catboost/catboost) | Gradient-boosted trees, strong on tabular features, CPU | Apache-2.0 (1.2.10) | free | **Yes, first:** the ML baseline. Features from minute bars, target the direction and size of the next h minutes, walk-forward by month, trades only above a probability threshold, net of costs. |
| 12 | [Nixtla/mlforecast](https://github.com/Nixtla/mlforecast) | Lag/rolling feature pipeline and forecasting with any regressor | Apache-2.0 (1.1.0) | free | **Yes, second:** its feature and cross-validation machinery with CatBoost inside, compared with our own features. Built for many series and longer horizons, so test whether it adds anything intraday. |
| 13 | [thuml/Time-Series-Library](https://github.com/thuml/Time-Series-Library) | Deep time-series models (TimesNet, PatchTST, iTransformer and others) | unverified (not on PyPI) | free; CPU only (slow) | Later: only once CatBoost sets a baseline. Without a GPU, small models and short runs only. |
| 14 | [Farama-Foundation/Gymnasium](https://github.com/Farama-Foundation/Gymnasium) | Environments for reinforcement learning | MIT (1.4.0) | free | Later, with care: an env wrapping our backtester (costs, stops) is useful in its own right. RL policies overfit market history easily: last on the list. |
| 15 | [keras-team/keras](https://github.com/keras-team/keras) | Neural networks (multi-backend) | Apache-2.0 (3.16.0) | free; CPU only | Later: same rule as 13. |

## AI and agents

| # | Repository | What it gives | Licence | Running cost | Fit and plan |
|---|---|---|---|---|---|
| 16 | [google/adk-python](https://github.com/google/adk-python) | Agent Development Kit | Apache-2.0 (2.17.1) | free with a **local open-weight model** (LiteLLM route to Ollama) | Not for trading decisions: limits are in code (AGENTS.md). Research and monitoring agents on a local model; see below. |
| 17 | [deepset-ai/haystack](https://github.com/deepset-ai/haystack) | RAG pipelines | Apache-2.0 (3.6.0) | free locally (ollama-haystack) | Same as 16: retrieval over our own room, trials and run reports. |
| 18 | [assafelovic/gpt-researcher](https://github.com/assafelovic/gpt-researcher) | Autonomous web research reports | MIT (0.17.0) | free locally (Ollama LLM and embeddings, DuckDuckGo retriever) | Same as 16. Slow on CPU; for overnight reports. |
| 19 | [camel-ai/camel](https://github.com/camel-ai/camel) | Multi-agent framework | Apache-2.0 (0.2.90) | free locally (ModelPlatformType.OLLAMA) | Same as 16; our hub already coordinates Claude Code and ChatGPT. |
| 20 | [FoundationAgents/MetaGPT](https://github.com/FoundationAgents/MetaGPT) | Multi-agent software company | MIT (0.8.2) | free locally (`api_type: ollama`) | Same as 16. Requires Python < 3.12: its own 3.11 environment. Its own generated code is never run on our servers (AGENTS.md). |

### Agents on local open-weight models (no cost)

The agent frameworks need a language model, not a paid key: each one can talk to a local
**Ollama** server (MIT) running an open-weight model such as **Qwen2.5** (Apache-2.0) on the
free GitHub runner (CPU). `.github/workflows/local-llm.yml` measures, without secrets:
generation speed, JSON-valid answers and accuracy on 20 labelled headlines
(`trading/local_llm.py`), and whether Haystack, LiteLLM (google-adk's route to non-Google
models) and CAMEL run on it. What a local model may do here:

- **Feature, tested like any other:** label free Alpaca news headlines (event type, likely
  direction) into a "macro or Fed event today" regime input, kept only if it improves
  out-of-sample results.
- **Research and monitoring:** summarise run outputs and room threads (Haystack retrieval
  over our own files), overnight research reports (gpt-researcher with DuckDuckGo).
Measured 2026-12-22 (runs 50970214729, 50970212030; 4 CPUs, 15 GB, no GPU, no secrets):

| model | event label | direction | valid JSON | speed | median answer |
|---|---|---|---|---|---|
| Qwen2.5 7B | 95% | 100% | 100% | 7.4 tokens/s | 2.9 s |
| Qwen2.5 1.5B | 50% | 75% | 100% | 19.5 tokens/s | 1.1 s |

Haystack (OllamaChatGenerator) and LiteLLM (google-adk's route) ran on both. CAMEL 0.2.90
imports `mcp.server.FastMCP`, which mcp 2 removed: it runs in its own environment with mcp < 2. Use 7B; 1.5B is not good enough.
The headlines are invented and easy: real news needs its own labelled test before use.

- **Never:** placing orders, choosing size, or running generated code. Speed rules out the
  per-minute decision path anyway (CPU: seconds per answer).

## Order of work (agreed in the room, thread trading-engine)

1. **Costs first:** calibrate on SIP national best bid/offer quotes (free history),
   not IEX quotes. The scalping verdict depends on this.
2. **Execution:** market, marketable limit and passive limit compared on the same
   signals: fill ratio, cost, missed opportunities (what an unfilled signal would have earned).
3. **Horizons 1 to 60 minutes**, with the calibrated costs.
4. **CatBoost + SciPy** baseline, walk-forward; then **MLForecast**; then tsfresh and finta
   feature sets; deep models (13, 15) and RL (14) last.
5. **Strategy families:** momentum, mean reversion and VWAP on bars. Order flow on SIP
   trades signed against quotes (Lee-Ready), and on Binance aggTrades (#2) for method research.
6. **Leverage:** simulation only (backtester and paper), after a strategy passes out of sample.

Every model, feature set and parameter choice is a trial in `trading/trials.json`. Out-of-sample
periods are never used for selection. The live paper session is never stopped or changed for research.
