"""Command-line forecast from a CSV of recent sales.

Usage:  python predict.py sample_history.csv --days 7 --out forecast.csv
"""
import argparse

import pandas as pd

from predictor import forecast, load_bundle, to_panel

ap = argparse.ArgumentParser(description="Forecast daily sales per product category from a CSV of recent sales.")
ap.add_argument("csv", help="daily panel (date, category, sales) or order items "
                            "(order_purchase_timestamp, product_category, price)")
ap.add_argument("--days", type=int, default=7, help="days to forecast (1 to 28)")
ap.add_argument("--out", help="save the forecast to this CSV")
args = ap.parse_args()

bundle = load_bundle()
fc = forecast(to_panel(pd.read_csv(args.csv)), bundle, args.days)
total = fc.groupby("date").predicted_sales.sum().round(2)
print(f"Model: {bundle['name']} (trained on data up to {bundle['trained_until']})")
print(total.rename("total predicted sales (BRL)").to_string())
if args.out:
    fc.to_csv(args.out, index=False)
    print("saved", args.out)
