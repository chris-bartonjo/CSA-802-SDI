# Module 6 Assignment: Data Integration and Prediction Model for E-Commerce Sales

Sales, customer and product tables from the Olist e-commerce dataset are cleaned and joined into one dataset, explored, turned into daily sales features per product category, and used to train Linear Regression, Random Forest and Gradient Boosting forecasters. The chosen model is served by a command-line tool and a small Flask web service that take a CSV upload.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python make_notebook.py                          # downloads the data, writes and runs ecommerce_sales.ipynb, saves model.joblib (about 30 s)
python predict.py sample_history.csv --days 7    # command-line forecast
python app.py                                    # web service on http://127.0.0.1:5066
```

## Data

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) (Kaggle, CC BY-NC-SA 4.0), downloaded with `kagglehub` (no login). About 100,000 orders from 2016 to 2018 in separate tables.

| Source | Tables used |
|---|---|
| Sales | orders, order items, payments |
| Customers | customers (state, region, purchase history) |
| Products | products, category translation, reviews (ratings) |

## Integration steps

* Cancelled and unavailable orders removed (98,207 of 99,441 kept).
* Purchase times read as Brasília time, stored in UTC, and converted to each customer's local time from the state's time zone (5.3% of orders have a different local hour).
* Purchase history built on `customer_unique_id`: `customer_id` is new for every order and would show no repeat buyers (2,888 of 94,990 customers bought more than once).
* Categories translated to English (two missing translations added by hand); 610 products without a category put in `unknown`; missing product sizes and text lengths filled with the category median.
* Duplicate reviews resolved (latest answered review per order); split payments summed per order.
* Joins checked with pandas `validate`; payment totals checked against item prices plus freight (248 orders differ by more than 1 BRL, flagged).
* Isolation Forest flags the most unusual 1% of items by price, freight and weight (kept, not deleted).

Output: `data/integrated_order_items.csv.gz` (112,101 items, 30 columns) and `data/daily_category_sales.csv`.

## Model

Daily sales (BRL) for the 12 largest categories plus `other`. Features: lags (1, 7, 14 days), 7 and 28 day averages, calendar and Black Friday week, and per-category aggregates from the training period (average price, rating, product count, repeat-customer share, sales per customer, Southeast share). Model chosen by 5-fold time series cross-validation; the last 8 weeks (28 June to 22 August 2018) are a held-out test.

| Model | CV MAE | Test MAE | Test RMSE | Test error on daily total |
|---|---:|---:|---:|---:|
| Naive (same weekday last week) | 1,004 | 1,150 | 1,776 | 26.6% |
| Mean of last 7 days | 780 | 887 | 1,334 | 25.0% |
| Linear Regression | 1,069 | 848 | 1,297 | 21.2% |
| **Random Forest** (chosen) | **764** | 849 | 1,291 | 21.5% |
| Gradient Boosting | 815 | 851 | 1,343 | 21.0% |

![forecast](figures/fig4_forecast.png)

## Interface

`predictor.py` holds the feature code shared by training and serving. Uploads may be a daily panel (`date, category, sales`) or raw order items (`order_purchase_timestamp, product_category, price`), with at least 28 days of history. Forecasts beyond one day are made one day at a time.

* `predict.py` prints the daily totals and can save the per-category forecast.
* `app.py` (Flask): `GET /` upload page (Quasar), `POST /api/predict` (form field `file`, optional `days`), `GET /sample.csv`, `GET /health`.

![web service](figures/fig5_app.png)

## Files

| File | What it is |
|---|---|
| `ecommerce_sales.ipynb` | Profiling, cleaning, integration, EDA, features, models, tests, with outputs |
| `make_notebook.py` | Writes and runs the notebook |
| `predictor.py` | Shared feature engineering and forecasting |
| `predict.py`, `app.py` | Command-line tool and web service |
| `sample_history.csv` | Example upload (last 60 days) |
| `data/` | Cleaned integrated dataset and daily category sales |
| `results.json` | All numbers used in the write-up |
| `pipeline.mmd`, `figures/` | Pipeline diagram and figures |
