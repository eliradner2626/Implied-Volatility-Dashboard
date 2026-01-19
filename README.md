# Volatility Lens – Implied Volatility Analytics Dashboard

Volatility Lens is a lightweight desktop application for exploring and analyzing implied volatility regimes using real market data from Interactive Brokers (TWS / IB Gateway). It provides a clean GUI for fetching historical implied volatility, computing volatility percentiles, identifying volatility regimes, and visualizing mean-reversion behavior. The goal of this project is to make implied volatility more intuitive and actionable through simple statistics and clear visualizations.

---

## 🚀 Features

- 🔌 Direct connection to Interactive Brokers  
  - Works with both TWS and IB Gateway (Paper or Live)  
  - Uses the official `ibapi` Python client  

- 📈 Implied Volatility History  
  - Fetches daily `OPTION_IMPLIED_VOLATILITY` bars for any equity symbol  
  - Supports custom durations and bar sizes  

- 📊 Volatility Regime Detection  
  - Rolling percentile ranking of implied volatility  
  - Automatically classifies volatility into regimes:  
    - LOW IV  
    - BELOW AVG IV  
    - MID IV  
    - ABOVE AVG IV  
    - HIGH IV  

- 🔁 Mean Reversion Analysis  
  - Compares current IV to forward average IV  
  - Splits data into high-vol and low-vol regimes  
  - Fits regression models to measure mean-reversion strength  

- 🧠 Intuitive Signals  
  - Color-coded regime labels  
  - Simple directional bias:  
    - High IV → mean reversion down  
    - Low IV → mean reversion up  

- 📉 Three Core Visualizations  
  1. Forward IV vs Current IV  
  2. Forward–Current IV Difference vs Current IV (Regime split)  
  3. IV Time Series with percentile bands  

- 💾 Export to CSV  
  - Save processed IV and percentile data for further analysis  

---

## 🧭 Typical Workflow

1. Start TWS or IB Gateway  
2. Enable API access in TWS:  
Edit → Global Configuration → API → Settings
✔ Enable ActiveX and Socket Clients
3. Run the app:  

