"""Write and run ecommerce_sales.ipynb (CSA 802 Module 6 assignment: data integration and sales prediction).

Run:  python make_notebook.py
It downloads the Olist data with kagglehub (no login), cleans and joins the tables, saves the integrated dataset,
draws the EDA figures, compares the models and saves model.joblib for predict.py and app.py.
"""
from pathlib import Path

import nbformat as nbf
from nbclient import NotebookClient

HERE = Path(__file__).resolve().parent
NB = HERE / "ecommerce_sales.ipynb"
cells = []
md = lambda s: cells.append(nbf.v4.new_markdown_cell(s.strip()))
code = lambda s: cells.append(nbf.v4.new_code_cell(s.strip()))

md("""
# Data Integration and Sales Prediction for an E-Commerce Platform

CSA 802 Systems and Data Integration, Module 6 assignment.

**Goal.** Join sales, customer and product data from separate tables into one clean dataset, explore it, build
features and train models that forecast daily sales per product category. The trained model is served through a
command-line tool (`predict.py`) and a small web service (`app.py`) that take a CSV upload.

**Data.** The *Brazilian E-Commerce Public Dataset by Olist* (Kaggle, CC BY-NC-SA 4.0). It holds about 100,000
real orders placed on the Olist marketplace from 2016 to 2018, split over separate tables in the way a real
platform stores them.

| Source | Table | Used for |
|---|---|---|
| Sales | orders, order items, payments | dates, quantities, prices, payment behaviour |
| Customers | customers | location (state and region), purchase history |
| Products | products, category translation, reviews | category, description, photos, weight, ratings |

Sellers and geolocation are not needed for the forecast and are left out.
""")

code("""
import json, os, warnings
warnings.filterwarnings("ignore")
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import joblib, kagglehub, sklearn
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor, IsolationForest, RandomForestRegressor
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
import predictor as P
warnings.filterwarnings("ignore")
pd.set_option("display.width", 150); pd.set_option("display.max_columns", 30)
FIG = "figures"; os.makedirs(FIG, exist_ok=True); os.makedirs("data", exist_ok=True)
plt.rcParams.update({"figure.dpi": 110, "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
                     "grid.alpha": 0.25, "font.size": 9, "axes.titlesize": 10})
BLUE, GREY, ORANGE = "#2a6fb0", "#9aa5b1", "#d9822b"

SRC = kagglehub.dataset_download("olistbr/brazilian-ecommerce")
read = lambda name: pd.read_csv(os.path.join(SRC, f"olist_{name}_dataset.csv"))
orders, items, payments, reviews = read("orders"), read("order_items"), read("order_payments"), read("order_reviews")
customers, products = read("customers"), read("products")
trans = pd.read_csv(os.path.join(SRC, "product_category_name_translation.csv"))
tables = {"orders": orders, "order_items": items, "payments": payments, "reviews": reviews,
          "customers": customers, "products": products, "category_translation": trans}
print("pandas", pd.__version__, "| scikit-learn", sklearn.__version__)
""")

md("""
## 1. Profiling the sources

Before cleaning, every table is checked for size, missing values, exact duplicate rows and duplicate keys.
""")

code("""
keys = {"orders": "order_id", "order_items": ["order_id", "order_item_id"], "payments": ["order_id", "payment_sequential"],
        "reviews": "review_id", "customers": "customer_id", "products": "product_id", "category_translation": "product_category_name"}
prof = pd.DataFrame({n: {"rows": len(t), "columns": t.shape[1], "cells missing": int(t.isna().sum().sum()),
                         "exact duplicate rows": int(t.duplicated().sum()),
                         "duplicate keys": int(t.duplicated(keys[n]).sum())} for n, t in tables.items()}).T
prof
""")

code("""
print("Missing values per column (non-zero only):")
for n, t in tables.items():
    m = t.isna().sum(); m = m[m > 0]
    if len(m): print(f"  {n}: {m.to_dict()}")
print("\\nOrder status:", orders.order_status.value_counts().to_dict())
print("Orders with more than one review:", int(reviews.order_id.duplicated().sum()))
print("Product categories without an English name:",
      sorted(set(products.product_category_name.dropna()) - set(trans.product_category_name)))
print("Customer ids:", customers.customer_id.nunique(), "| real customers (customer_unique_id):", customers.customer_unique_id.nunique())
""")

md("""
**Problems found.**

* **Missing values.** 610 products have no category, name or description length, and 2 have no size or weight.
  Comment text in reviews is mostly empty, but it is not used. Some orders have no delivery dates (not delivered).
* **Duplicates.** No exact duplicate rows, but 814 review ids repeat and some orders have more than one review.
* **Inconsistent codes.** Two category names have no English translation.
* **Identity.** `customer_id` is new for every order. The real person is `customer_unique_id`, so purchase history
  must be built on that key (an entity resolution step done for us by the platform).
* **Status.** Cancelled and unavailable orders are not real sales.
* **Time zones.** Timestamps are in Brasília time, but Brazil has four time zones and the south and south-east used
  daylight saving time until 2019.
""")

md("""
## 2. Cleaning each source

### 2.1 Orders and time zones

Cancelled and unavailable orders are removed. Purchase times are read as Brasília time (`America/Sao_Paulo`,
daylight saving handled by `zoneinfo`) and stored in **UTC**, the safe common format. The customer's **local**
purchase hour is then found from the time zone of the customer's state. Sales days stay in Brasília time, the
platform's business day.
""")

code("""
o = orders[~orders.order_status.isin(["canceled", "unavailable"])].copy()
print("Orders kept:", len(o), "of", len(orders))
for c in ["order_purchase_timestamp", "order_delivered_customer_date", "order_estimated_delivery_date"]:
    o[c] = pd.to_datetime(o[c])
brt = o.order_purchase_timestamp.dt.tz_localize("America/Sao_Paulo", ambiguous="NaT", nonexistent="shift_forward")
o["purchase_utc"] = brt.dt.tz_convert("UTC")
o["purchase_date"] = o.order_purchase_timestamp.dt.normalize()
o["delivery_days"] = (o.order_delivered_customer_date - o.order_purchase_timestamp).dt.total_seconds() / 86400
o["late"] = (o.order_delivered_customer_date > o.order_estimated_delivery_date).astype("Int64").where(o.order_delivered_customer_date.notna())
print("Purchase times that fell in a daylight saving gap or overlap:", int(o.purchase_utc.isna().sum()))
""")

code("""
STATE_TZ = {"AC": "America/Rio_Branco", "AM": "America/Manaus", "RR": "America/Boa_Vista", "RO": "America/Porto_Velho",
            "MT": "America/Cuiaba", "MS": "America/Campo_Grande", "PA": "America/Belem", "AP": "America/Belem",
            "TO": "America/Araguaina", "MA": "America/Fortaleza", "PI": "America/Fortaleza", "CE": "America/Fortaleza",
            "RN": "America/Fortaleza", "PB": "America/Fortaleza", "PE": "America/Recife", "AL": "America/Maceio",
            "SE": "America/Maceio", "BA": "America/Bahia"}       # all other states use America/Sao_Paulo
REGION = {**{s: "North" for s in ["AC", "AM", "AP", "PA", "RO", "RR", "TO"]},
          **{s: "Northeast" for s in ["AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"]},
          **{s: "Center-West" for s in ["DF", "GO", "MS", "MT"]},
          **{s: "Southeast" for s in ["ES", "MG", "RJ", "SP"]}, **{s: "South" for s in ["PR", "RS", "SC"]}}

cust = customers.copy()
cust["customer_state"] = cust.customer_state.str.upper().str.strip()
cust["customer_city"] = cust.customer_city.str.strip().str.lower()
cust["region"] = cust.customer_state.map(REGION)
o = o.merge(cust[["customer_id", "customer_unique_id", "customer_state", "customer_city", "region"]],
            on="customer_id", how="left", validate="one_to_one")
o["tz"] = o.customer_state.map(STATE_TZ).fillna("America/Sao_Paulo")
o["local_hour"] = np.nan
for tz, idx in o.groupby("tz").groups.items():
    o.loc[idx, "local_hour"] = o.loc[idx, "purchase_utc"].dt.tz_convert(ZoneInfo(tz)).dt.hour
diff = (o.order_purchase_timestamp.dt.hour != o.local_hour).mean()
print(f"Orders whose local hour differs from the Brasília hour: {diff:.1%}")
print("Regions:", o.region.value_counts().to_dict())
""")

md("""
### 2.2 Customers: purchase history on the real customer key

Order counts and first purchase dates are built on `customer_unique_id`. Using `customer_id` would make every
customer look new.
""")

code("""
hist = o.groupby("customer_unique_id").agg(customer_orders=("order_id", "nunique"), first_purchase=("purchase_date", "min"))
o = o.merge(hist, on="customer_unique_id", how="left")
o["repeat_customer"] = (o.customer_orders > 1).astype(int)
print("Customers:", len(hist), "| buying more than once:", int((hist.customer_orders > 1).sum()),
      f"({(hist.customer_orders > 1).mean():.1%})")
print("If customer_id were used, repeat buyers would be:", int(o.customer_id.duplicated().sum()))
""")

md("""
### 2.3 Products: translation and missing values

Missing categories become `unknown`. The two untranslated categories get an English name by hand. Missing
size, weight and description values are filled with the **median of the same category**, which is closer than the
overall median.
""")

code("""
extra = pd.DataFrame({"product_category_name": ["pc_gamer", "portateis_cozinha_e_preparadores_de_alimentos"],
                      "product_category_name_english": ["pc_gamer", "kitchen_portables_and_food_preparers"]})
tr = pd.concat([trans, extra], ignore_index=True)
pr = products.rename(columns={"product_name_lenght": "product_name_length", "product_description_lenght": "product_description_length"})
pr = pr.merge(tr, on="product_category_name", how="left", validate="many_to_one")
pr["product_category"] = pr.product_category_name_english.fillna("unknown").str.lower()
num_cols = ["product_name_length", "product_description_length", "product_photos_qty", "product_weight_g",
            "product_length_cm", "product_height_cm", "product_width_cm"]
before = int(pr[num_cols].isna().sum().sum())
pr[num_cols] = pr.groupby("product_category")[num_cols].transform(lambda s: s.fillna(s.median()))
pr[num_cols] = pr[num_cols].fillna(pr[num_cols].median())
print("Missing product values filled:", before, "| left:", int(pr[num_cols].isna().sum().sum()))
print("Categories:", pr.product_category.nunique(), "| products in 'unknown':", int((pr.product_category == "unknown").sum()))
pr = pr.drop(columns=["product_category_name", "product_category_name_english"])
""")

md("""
### 2.4 Reviews and payments: one row per order

Duplicate reviews are resolved by keeping the **latest answered** review for each order. Payments can be split
(vouchers plus card), so they are summed per order, with the main payment type and the number of instalments kept.
""")

code("""
rv = reviews.copy()
rv["review_answer_timestamp"] = pd.to_datetime(rv.review_answer_timestamp)
rv = rv.sort_values("review_answer_timestamp").drop_duplicates("order_id", keep="last")
print("Reviews:", len(reviews), "-> one per order:", len(rv))
pay = payments.sort_values("payment_value", ascending=False).groupby("order_id").agg(
    payment_total=("payment_value", "sum"), payment_type=("payment_type", "first"),
    installments=("payment_installments", "max"), payment_parts=("payment_sequential", "count")).reset_index()
print("Payment rows:", len(payments), "-> one per order:", len(pay))
""")

md("""
## 3. Integration

The cleaned tables are joined on their keys, starting from the order items (one row per product sold). Each join
uses `validate` so pandas stops if a key that should be unique is not. Row counts are checked after every join.
""")

code("""
it = items.copy()
it["shipping_limit_date"] = pd.to_datetime(it.shipping_limit_date)
df = (it.merge(o.drop(columns=["tz"]), on="order_id", how="inner", validate="many_to_one")
        .merge(pr, on="product_id", how="left", validate="many_to_one")
        .merge(rv[["order_id", "review_score"]], on="order_id", how="left", validate="many_to_one")
        .merge(pay, on="order_id", how="left", validate="many_to_one"))
print("Order items:", len(items), "| after keeping valid orders and joining:", len(df))
print("Items without a review:", int(df.review_score.isna().sum()), "| without a payment:", int(df.payment_total.isna().sum()))
""")

md("""
**Consistency check across sources.** The payment total of an order should equal the sum of its item prices
plus freight. Orders that differ by more than 1 BRL are flagged (instalment interest is the usual cause).
""")

code("""
chk = df.groupby("order_id").agg(items_total=("price", "sum"), freight=("freight_value", "sum"), paid=("payment_total", "first"))
chk["gap"] = chk.paid - chk.items_total - chk.freight
bad = chk.gap.abs() > 1
print(f"Orders where payment and items differ by more than 1 BRL: {int(bad.sum())} of {len(chk)} ({bad.mean():.1%})")
print("Median gap in those orders:", round(chk.gap[bad].median(), 2), "BRL")
df = df.merge(chk[["gap"]].rename(columns={"gap": "payment_gap"}), on="order_id", how="left")
""")

md("""
**Outliers.** An Isolation Forest looks at price, freight and weight together and flags the most unusual 1% of
items. They are **flagged, not deleted**. A sofa or a fridge is expensive but is still a real sale.
""")

code("""
X = np.log1p(df[["price", "freight_value", "product_weight_g"]])
df["outlier_flag"] = (IsolationForest(contamination=0.01, random_state=42).fit_predict(X) == -1).astype(int)
print("Items flagged:", int(df.outlier_flag.sum()))
print(df.groupby("outlier_flag")[["price", "freight_value", "product_weight_g"]].median().rename(index={0: "normal", 1: "flagged"}))
""")

code("""
keep = ["order_id", "order_item_id", "product_id", "seller_id", "order_status", "order_purchase_timestamp", "purchase_utc",
        "purchase_date", "local_hour", "price", "freight_value", "product_category", "product_name_length",
        "product_description_length", "product_photos_qty", "product_weight_g", "customer_unique_id", "customer_state",
        "customer_city", "region", "customer_orders", "repeat_customer", "review_score", "payment_type", "installments",
        "payment_total", "payment_gap", "delivery_days", "late", "outlier_flag"]
integrated = df[keep].sort_values(["order_purchase_timestamp", "order_id", "order_item_id"]).reset_index(drop=True)
integrated.to_csv("data/integrated_order_items.csv.gz", index=False)
print("Saved data/integrated_order_items.csv.gz:", integrated.shape)
integrated.head(3)
""")

md("""
## 4. Exploratory data analysis

The sales trend is checked first, to decide which period is complete enough to model.
""")

code("""
daily = integrated.groupby("purchase_date").price.sum()
cnt = integrated.groupby("purchase_date").order_id.nunique()
print("First and last purchase dates:", daily.index.min().date(), daily.index.max().date())
print("Orders per month (first and last months):")
m = integrated.groupby(integrated.purchase_date.dt.to_period("M")).order_id.nunique()
print(pd.concat([m.head(4), m.tail(4)]).to_string())
""")

md("""
Before 2017 there are only a few hundred orders, and after 22 August 2018 the data stops abruptly. The study
period is therefore **1 January 2017 to 22 August 2018** (599 days).
""")

code("""
START, END = pd.Timestamp("2017-01-01"), pd.Timestamp("2018-08-22")
data = integrated[(integrated.purchase_date >= START) & (integrated.purchase_date <= END)].copy()
daily = data.groupby("purchase_date").price.sum().reindex(pd.date_range(START, END), fill_value=0)
bf = daily.idxmax()
print("Items in the study period:", len(data), "| revenue (BRL):", round(data.price.sum()))
print("Busiest day:", bf.date(), "| sales:", round(daily.max()), "BRL | typical day (median):", round(daily.median()), "BRL")

fig, ax = plt.subplots(figsize=(9, 3.2))
ax.plot(daily.index, daily.values / 1000, color=GREY, lw=0.8, label="Daily sales")
ax.plot(daily.index, daily.rolling(7, center=True).mean() / 1000, color=BLUE, lw=2, label="7-day average")
ax.annotate("Black Friday 2017", xy=(bf, daily.max() / 1000), xytext=(bf + pd.Timedelta(days=40), daily.max() / 1000 * 0.95),
            arrowprops=dict(arrowstyle="-", color="0.4"), fontsize=8)
ax.set_ylabel("Sales (thousand BRL)"); ax.legend(frameon=False, loc="upper left"); ax.set_title("Daily sales, January 2017 to August 2018")
fig.tight_layout(); fig.savefig(f"{FIG}/fig2_trend.png", dpi=200); plt.show()
""")

code("""
fig, axs = plt.subplots(2, 2, figsize=(9, 6.2))
dow = daily.groupby(daily.index.dayofweek).mean() / 1000
axs[0, 0].bar(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], dow.values, color=BLUE, width=0.6)
axs[0, 0].set_title("Average sales by day of week (thousand BRL)")

top = data.groupby("product_category").price.sum().nlargest(10).sort_values() / 1e6
axs[0, 1].barh(top.index.str.replace("_", " "), top.values, color=BLUE, height=0.6)
axs[0, 1].set_title("Top 10 categories by sales (million BRL)")

orders_r = data.drop_duplicates("order_id")
reg = pd.DataFrame({"sales": data.groupby("region").price.sum() / 1e6,
                    "aov": data.groupby("order_id").agg(region=("region", "first"), v=("price", "sum")).groupby("region").v.mean()})
reg = reg.sort_values("sales")
axs[1, 0].barh(reg.index, reg.sales, color=BLUE, height=0.6)
for y, (s, a) in enumerate(zip(reg.sales, reg.aov)):
    axs[1, 0].text(s + 0.05, y, f"avg order {a:.0f} BRL", va="center", fontsize=8, color="0.3")
axs[1, 0].set_xlim(0, reg.sales.max() * 1.45)
axs[1, 0].set_title("Sales by customer region (million BRL)")

hour = orders_r.groupby("local_hour").order_id.count() / 1000
axs[1, 1].plot(hour.index, hour.values, color=BLUE, lw=2, marker="o", ms=3)
axs[1, 1].set_xticks(range(0, 24, 3)); axs[1, 1].set_title("Orders by customer local hour (thousands)")
fig.tight_layout(); fig.savefig(f"{FIG}/fig3_eda.png", dpi=200); plt.show()
print(reg.round(2))
""")

code("""
cust_view = data.groupby("customer_unique_id").agg(orders=("order_id", "nunique"), spend=("price", "sum"), region=("region", "first"))
print("Average spend per customer (BRL):", round(cust_view.spend.mean(), 1))
print("Spend of repeat against one-time customers (BRL):", cust_view.groupby(cust_view.orders > 1).spend.mean().round(1).to_dict())
rating = data.groupby("product_category").agg(sales=("price", "sum"), rating=("review_score", "mean"), items=("price", "size"))
rating = rating[rating["items"] >= 200]
print("Correlation of category rating with category sales:", round(rating[["sales", "rating"]].corr().iloc[0, 1], 2))
print("Late deliveries:", f"{data.late.mean():.1%}", "| average review when late:", round(data[data.late == 1].review_score.mean(), 2),
      "| on time:", round(data[data.late == 0].review_score.mean(), 2))
print("Payment types:", data.drop_duplicates("order_id").payment_type.value_counts(normalize=True).round(3).to_dict())
""")

md("""
## 5. Feature engineering

The model predicts **daily sales (BRL) per product category**. The 12 categories with the highest sales in the
training period are modelled one by one, and all others are summed into `other`.

* **Time features.** Day of week, month, day of month, a smooth yearly cycle (sine and cosine of the day of year)
  and a Black Friday week flag.
* **History features.** Sales 1, 7 and 14 days earlier, and the average of the previous 7 and 28 days.
* **Aggregated customer and product features per category** (training period only, so the test period does not leak
  in). Average price, average review score, number of products, share of repeat customers, average sales per
  customer and the share of sales going to the Southeast region.
* **Encoding and scaling.** The category is one-hot encoded and numeric features are standardised inside each model
  pipeline.

The last **8 weeks** (28 June to 22 August 2018) are held out as a test period that no model sees in training.
""")

code("""
TEST_START = END - pd.Timedelta(days=55)
train_items = data[data.purchase_date < TEST_START]
TOP = train_items.groupby("product_category").price.sum().nlargest(12).index.tolist()

def static_features(items):
    g = items.assign(category=np.where(items.product_category.isin(TOP), items.product_category, "other")).groupby("category")
    return pd.DataFrame({
        "cat_avg_price": g.price.mean(),
        "cat_avg_review": g.review_score.mean(),
        "cat_products": g.product_id.nunique(),
        "cat_repeat_share": g.repeat_customer.mean(),
        "cat_sales_per_customer": g.price.sum() / g.customer_unique_id.nunique(),
        "cat_southeast_share": g.apply(lambda x: x.loc[x.region == "Southeast", "price"].sum() / x.price.sum()),
    })

raw_panel = P.to_panel(data.rename(columns={"product_category": "category", "price": "sales", "purchase_date": "date"})
                       [["date", "category", "sales"]])
raw_panel.to_csv("data/daily_category_sales.csv", index=False)
panel = P.group_categories(raw_panel, TOP)
static_train = static_features(train_items)
feats = P.make_features(panel, static_train).dropna(subset=P.LAGGED)
train = feats[feats.date < TEST_START]; test = feats[feats.date >= TEST_START]
print("Modelled categories:", TOP)
print("Rows (category-days): train", len(train), "| test", len(test), "| features", len(P.NUMERIC) + 1)
static_train.round(2)
""")

md("""
## 6. Models and evaluation

Three models from the brief are compared with two simple baselines.

* **Baselines.** The same weekday last week (`lag_7`), and the average of the last 7 days.
* **Linear Regression**, **Random Forest** and **Gradient Boosting** (scikit-learn's histogram gradient boosting).

The model is **chosen on the cross-validation score**. The test period is used only once at the end, to report
how the chosen model does on days it has never seen.

**Cross-validation.** `TimeSeriesSplit` with 5 folds on the training period. Each fold trains on earlier days and
tests on the days that follow, so the model never learns from the future. Scores are **MAE** (average error in
BRL) and **RMSE** (which punishes big misses more).
""")

code("""
def pipe(model):
    pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), ["category"]),
                             ("num", StandardScaler(), P.NUMERIC)])
    return Pipeline([("prep", pre), ("model", model)])

MODELS = {
    "Linear Regression": lambda: pipe(LinearRegression()),
    "Random Forest": lambda: pipe(RandomForestRegressor(n_estimators=300, min_samples_leaf=3, max_features=0.5, n_jobs=-1, random_state=42)),
    "Gradient Boosting": lambda: pipe(HistGradientBoostingRegressor(max_iter=400, learning_rate=0.04, max_leaf_nodes=15,
                                                                   l2_regularization=1.0, random_state=42)),
}
rmse = lambda y, p: float(np.sqrt(mean_squared_error(y, p)))
days = np.sort(train.date.unique())
cv_rows = []
for fold, (a, b) in enumerate(TimeSeriesSplit(n_splits=5).split(days)):
    tr, va = train[train.date.isin(days[a])], train[train.date.isin(days[b])]
    preds = {"Naive (last week)": va.lag_7, "Mean of last 7 days": va.mean_7}
    for name, make in MODELS.items():
        preds[name] = np.clip(make().fit(tr[P.FEATURES], tr.sales).predict(va[P.FEATURES]), 0, None)
    for name, p in preds.items():
        cv_rows.append({"model": name, "fold": fold + 1, "MAE": mean_absolute_error(va.sales, p), "RMSE": rmse(va.sales, p)})
cv = pd.DataFrame(cv_rows).groupby("model", sort=False)[["MAE", "RMSE"]].agg(["mean", "std"]).round(0)
cv
""")

code("""
test_rows, test_preds, fitted = [], {}, {}
base = {"Naive (last week)": test.lag_7.values, "Mean of last 7 days": test.mean_7.values}
for name, p in base.items():
    test_preds[name] = p
for name, make in MODELS.items():
    fitted[name] = make().fit(train[P.FEATURES], train.sales)
    test_preds[name] = np.clip(fitted[name].predict(test[P.FEATURES]), 0, None)
tot_true = test.groupby("date").sales.sum()
for name, p in test_preds.items():
    tot = pd.Series(p, index=test.index).groupby(test.date).sum()
    test_rows.append({"model": name, "MAE": mean_absolute_error(test.sales, p), "RMSE": rmse(test.sales, p),
                      "total MAE": mean_absolute_error(tot_true, tot),
                      "total MAPE %": float((abs(tot - tot_true) / tot_true).mean() * 100)})
holdout = pd.DataFrame(test_rows).set_index("model").round(1)
BEST = cv.loc[list(MODELS), ("MAE", "mean")].idxmin()      # chosen on cross-validation, not on the test period
print("Model chosen by cross-validation:", BEST)
holdout
""")

code("""
fig, ax = plt.subplots(figsize=(9, 3.2))
ax.plot(tot_true.index, tot_true.values / 1000, color="0.2", lw=1.6, label="Actual")
best_tot = pd.Series(test_preds[BEST], index=test.index).groupby(test.date).sum()
naive_tot = pd.Series(test_preds["Naive (last week)"], index=test.index).groupby(test.date).sum()
ax.plot(best_tot.index, best_tot.values / 1000, color=BLUE, lw=2, label=BEST)
ax.plot(naive_tot.index, naive_tot.values / 1000, color=ORANGE, lw=1.2, ls="--", label="Naive (last week)")
ax.set_ylabel("Sales (thousand BRL)"); ax.legend(frameon=False, ncol=3, loc="upper left")
ax.set_title("Test period, total daily sales: actual against predicted")
ax.set_ylim(0, max(tot_true.max(), best_tot.max(), naive_tot.max()) / 1000 * 1.2)
fig.tight_layout(); fig.savefig(f"{FIG}/fig4_forecast.png", dpi=200); plt.show()
""")

code("""
pi = permutation_importance(fitted[BEST], test[P.FEATURES], test.sales, n_repeats=5, random_state=42,
                            scoring="neg_mean_absolute_error")
imp = pd.Series(pi.importances_mean, index=P.FEATURES).sort_values(ascending=False)
print("Permutation importance (rise in MAE, BRL, when a feature is shuffled):")
print(imp.round(1).head(10).to_string())
""")

md("""
## 7. Saving the model for the interface

The best model is refitted on the whole study period (training and test days) so it uses the newest data, and is
saved with its category list and category features. The last 60 days of sales are saved as `sample_history.csv`,
an example upload for `predict.py` and `app.py`.
""")

code("""
final_static = static_features(data)
final_feats = P.make_features(panel, final_static).dropna(subset=P.LAGGED)
final = MODELS[BEST]().fit(final_feats[P.FEATURES], final_feats.sales)
bundle = {"name": BEST, "model": final, "static": final_static, "categories": TOP,
          "trained_until": str(END.date()), "holdout": holdout.loc[BEST].to_dict()}
joblib.dump(bundle, "model.joblib", compress=3)
sample = raw_panel[raw_panel.date > END - pd.Timedelta(days=60)]
sample.to_csv("sample_history.csv", index=False)
fc = P.forecast(P.to_panel(sample), P.load_bundle(), days=7)
print("model.joblib saved,", round(os.path.getsize("model.joblib") / 1e6, 1), "MB | sample rows:", len(sample))
print(fc.groupby("date").predicted_sales.sum().round(0).to_string())
""")

md("""
## 8. Testing the web service

The Flask app is tested with its built-in test client. A CSV upload returns a 7-day forecast and a bad file
returns a clear error.
""")

code("""
import io, importlib, app as web
importlib.reload(web)
c = web.app.test_client()
print("GET /health ->", c.get("/health").get_json()["model"])
r = c.post("/api/predict", data={"file": (open("sample_history.csv", "rb"), "sample_history.csv"), "days": "7"},
           content_type="multipart/form-data")
j = r.get_json(); print("POST /api/predict ->", r.status_code, "|", len(j["forecast"]), "rows |", j["totals"][:2])
r = c.post("/api/predict", data={"file": (io.BytesIO(b"a,b\\n1,2\\n"), "bad.csv")}, content_type="multipart/form-data")
print("Bad CSV ->", r.status_code, r.get_json()["error"])
""")

code("""
res = {"versions": {"pandas": pd.__version__, "scikit-learn": sklearn.__version__},
       "profile": prof.to_dict(), "orders_kept": int(len(o)), "orders_total": int(len(orders)),
       "customers": int(len(hist)), "repeat_customers": int((hist.customer_orders > 1).sum()),
       "local_hour_differs": round(float(diff), 4), "payment_gap_orders": int(bad.sum()), "payment_orders": int(len(chk)),
       "outliers_flagged": int(df.outlier_flag.sum()), "integrated_rows": int(len(integrated)),
       "study_items": int(len(data)), "study_revenue": float(data.price.sum()),
       "busiest_day": str(bf.date()), "busiest_sales": float(daily.max()), "median_day": float(daily.median()),
       "dow_mean": dow.round(2).to_dict(), "regions": reg.round(3).to_dict(),
       "spend_per_customer": float(cust_view.spend.mean()),
       "top_categories": TOP, "train_rows": int(len(train)), "test_rows": int(len(test)),
       "test_start": str(TEST_START.date()), "end": str(END.date()),
       "cv": {m: {"MAE": float(r[("MAE", "mean")]), "RMSE": float(r[("RMSE", "mean")])} for m, r in cv.iterrows()},
       "holdout": holdout.to_dict("index"), "best": BEST, "importance": imp.round(1).head(8).to_dict(),
       "late_share": float(data.late.mean()),
       "review_late": float(data[data.late == 1].review_score.mean()), "review_on_time": float(data[data.late == 0].review_score.mean())}
with open("results.json", "w") as f:
    json.dump(res, f, indent=1, default=str)
print(json.dumps({k: res[k] for k in ["best", "holdout"]}, indent=1))
""")

nb = nbf.v4.new_notebook()
nb["cells"] = cells
nb.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
if __name__ == "__main__":
    NotebookClient(nb, timeout=1800, resources={"metadata": {"path": str(HERE)}}).execute()
    nbf.write(nb, NB)
    print("wrote", NB)
