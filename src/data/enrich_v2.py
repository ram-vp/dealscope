"""ROCE from Yahoo annual statements, used by refresh_quarterly_fundamentals.py.

Moved from archive/data_pipeline_scripts/enrich_v2.py. Only the ROCE fetch is
kept; the one-time pledge and market-cap backfill that lived beside it is gone.
The formula is unchanged.
"""
import time

import yfinance as yf


def scalar_at(df, label, period):
    if label not in df.index or period not in df.columns:
        return None
    value = df.loc[label, period]
    try:
        if value is None or str(value).lower() == "nan":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_roce(symbol):
    """Return the most-recent annual EBIT/(assets-current liabilities) x 100.

    ROCE is intentionally blank for banks/financial companies whose Yahoo
    balance sheets do not expose Current Liabilities, rather than substituting
    an unrelated return ratio.
    """
    last_reason = ""
    for attempt in range(3):
        try:
            # GYFTR was listed on NSE only days ago after LKP Finance's name
            # change; Yahoo has the active BSE instrument but not the NSE one.
            ticker = yf.Ticker(symbol + (".BO" if symbol == "GYFTR" else ".NS"))
            # yfinance exposes this same Yahoo annual-statement request through
            # its financials object.  Asking for the three required facts in a
            # single yfinance timeseries call prevents a second request per name.
            statement = ticker._fundamentals.financials._get_financials_time_series(
                "yearly", ["EBIT", "TotalAssets", "CurrentLiabilities"])
            if statement.empty:
                raise ValueError("Yahoo annual statement unavailable")
            needed = {"TotalAssets", "CurrentLiabilities", "EBIT"}
            missing = sorted(needed - set(statement.index))
            if missing:
                return "", "Yahoo statement missing " + ", ".join(missing)
            for period in statement.columns:
                ebit = scalar_at(statement, "EBIT", period)
                assets = scalar_at(statement, "TotalAssets", period)
                liabilities = scalar_at(statement, "CurrentLiabilities", period)
                if ebit is None or assets is None or liabilities is None:
                    continue
                capital_employed = assets - liabilities
                if capital_employed <= 0:
                    return "", "non-positive capital employed in latest complete Yahoo period"
                return f"{round(100 * ebit / capital_employed, 4)}", ""
            return "", "no Yahoo annual period with EBIT, Total Assets and Current Liabilities"
        except Exception as exc:  # endpoint throttles are transient
            last_reason = str(exc).replace("\n", " ")[:180]
            time.sleep(3 * (attempt + 1))
    return "", "Yahoo annual statements unavailable after 3 attempts: " + last_reason
