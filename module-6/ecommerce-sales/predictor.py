"""Shared feature engineering and forecasting for the e-commerce sales model.

The notebook, the command-line tool (predict.py) and the web service (app.py) all use these functions,
so the features seen in training are built in exactly the same way when new data is uploaded.
"""
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
MODEL_PATH = HERE / "model.joblib"

LAGS = [1, 7, 14]
WINDOWS = [7, 28]
MIN_HISTORY = max(max(LAGS), max(WINDOWS))          # days of history needed per category
BLACK_FRIDAYS = pd.to_datetime(["2016-11-25", "2017-11-24", "2018-11-23", "2019-11-29"])
STATIC = ["cat_avg_price", "cat_avg_review", "cat_products", "cat_repeat_share",
          "cat_sales_per_customer", "cat_southeast_share"]
CALENDAR = ["dow", "month", "day", "doy_sin", "doy_cos", "black_friday_week"]
LAGGED = [f"lag_{l}" for l in LAGS] + [f"mean_{w}" for w in WINDOWS]
NUMERIC = LAGGED + CALENDAR + STATIC
FEATURES = ["category"] + NUMERIC


def to_panel(df):
    """Turn an uploaded CSV into a daily sales panel (date, category, sales).

    Two layouts are accepted. A daily panel with date, category and sales columns, or raw order items with
    order_purchase_timestamp, product_category and price. Days with no sales are filled with 0.
    """
    cols = {c.lower().strip(): c for c in df.columns}
    if {"date", "category", "sales"} <= cols.keys():
        p = df.rename(columns={cols["date"]: "date", cols["category"]: "category", cols["sales"]: "sales"})
        p = p[["date", "category", "sales"]].copy()
    elif {"order_purchase_timestamp", "product_category", "price"} <= cols.keys():
        p = df.rename(columns={cols["order_purchase_timestamp"]: "ts", cols["product_category"]: "category",
                               cols["price"]: "sales"})
        p["date"] = pd.to_datetime(p.ts, errors="coerce").dt.normalize()
        p = p[["date", "category", "sales"]]
    else:
        raise ValueError("The CSV needs either the columns date, category and sales, "
                         "or order_purchase_timestamp, product_category and price.")
    p["date"] = pd.to_datetime(p.date, errors="coerce").dt.normalize()
    p["sales"] = pd.to_numeric(p.sales, errors="coerce")
    p["category"] = p.category.astype(str).str.strip().str.lower()
    p = p.dropna(subset=["date", "sales"])
    if p.empty:
        raise ValueError("No usable rows were found in the CSV.")
    p = p.groupby(["date", "category"], as_index=False).sales.sum()
    days = pd.date_range(p.date.min(), p.date.max(), freq="D")
    full = pd.MultiIndex.from_product([days, sorted(p.category.unique())], names=["date", "category"])
    return p.set_index(["date", "category"]).reindex(full, fill_value=0.0).reset_index()


def group_categories(panel, keep):
    """Categories outside the modelled list are summed into 'other'."""
    p = panel.copy()
    p["category"] = np.where(p.category.isin(keep), p.category, "other")
    return p.groupby(["date", "category"], as_index=False).sales.sum()


def make_features(panel, static):
    """Lag, rolling, calendar and category features for every (date, category) row."""
    p = panel.sort_values(["category", "date"]).reset_index(drop=True).copy()
    g = p.groupby("category")["sales"]
    for l in LAGS:
        p[f"lag_{l}"] = g.shift(l)
    for w in WINDOWS:
        p[f"mean_{w}"] = g.transform(lambda s, w=w: s.shift(1).rolling(w).mean())
    d = p.date
    p["dow"] = d.dt.dayofweek
    p["month"] = d.dt.month
    p["day"] = d.dt.day
    doy = d.dt.dayofyear
    p["doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
    p["doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
    near = np.zeros(len(p), dtype=bool)
    for bf in BLACK_FRIDAYS:
        near |= ((d - bf).dt.days >= -3) & ((d - bf).dt.days <= 3)
    p["black_friday_week"] = near.astype(int)
    st = static.reindex(p.category.unique())
    st = st.fillna(static.median())
    return p.merge(st, left_on="category", right_index=True, how="left")


def load_bundle(path=MODEL_PATH):
    return joblib.load(path)


def forecast(history, bundle, days=7):
    """Forecast the next `days` days of sales per category, one day at a time.

    Each predicted day is added to the history so the next day's lag features can use it.
    """
    if not 1 <= int(days) <= 28:
        raise ValueError("days must be between 1 and 28.")
    panel = group_categories(history, bundle["categories"])
    have = panel.groupby("category").date.nunique()
    if have.min() < MIN_HISTORY:
        raise ValueError(f"At least {MIN_HISTORY} days of history are needed for every category.")
    last = panel.date.max()
    model, static = bundle["model"], bundle["static"]
    for step in range(1, int(days) + 1):
        day = last + pd.Timedelta(days=step)
        new = pd.DataFrame({"date": day, "category": panel.category.unique(), "sales": np.nan})
        panel = pd.concat([panel, new], ignore_index=True)
        feats = make_features(panel, static)
        rows = feats[feats.date == day]
        pred = np.clip(model.predict(rows[FEATURES]), 0, None)
        panel.loc[panel.date == day, "sales"] = panel.loc[panel.date == day, "category"].map(
            dict(zip(rows.category, pred)))
    out = panel[panel.date > last].rename(columns={"sales": "predicted_sales"})
    out["predicted_sales"] = out.predicted_sales.round(2)
    return out.sort_values(["date", "category"]).reset_index(drop=True)
