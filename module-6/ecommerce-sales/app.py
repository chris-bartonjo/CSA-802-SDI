"""Small web service for the sales forecast.

Run:  python app.py   then open http://127.0.0.1:5066
  GET  /              upload page (Quasar)
  POST /api/predict   form field 'file' (CSV) and optional 'days' -> JSON forecast
  GET  /sample.csv    example input (the last 60 days of the cleaned data)
  GET  /health        model name and training date
"""
import io

import pandas as pd
from flask import Flask, jsonify, request, send_file

from predictor import HERE, forecast, load_bundle, to_panel

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
BUNDLE = load_bundle()

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sales Forecast</title>
<link href="https://fonts.googleapis.com/css?family=Roboto:400,500,700|Material+Icons" rel="stylesheet">
<link href="https://cdn.jsdelivr.net/npm/quasar@2.16.9/dist/quasar.prod.css" rel="stylesheet">
<style>.top a{color:white;text-decoration:none;margin-left:20px}.top a:hover{text-decoration:underline}</style>
</head><body>
<div id="q-app">
  <q-layout view="hHh lpR fFf">
    <q-header class="bg-primary text-white">
      <div class="row items-center no-wrap q-px-md q-py-sm top">
        <div class="text-subtitle1 text-weight-medium">E-Commerce Sales Forecast</div>
        <q-space></q-space>
        <a href="/">Forecast</a><a href="/sample.csv">Sample CSV</a><a href="/health">Model</a>
      </div>
    </q-header>
    <q-page-container><q-page class="q-pa-md" style="max-width:960px;margin:auto">
      <p class="text-body2">Upload a CSV of recent daily sales (columns date, category, sales) or raw order items
      (order_purchase_timestamp, product_category, price). At least 28 days are needed.
      Model {{ model }}, trained on data up to {{ trained }}.</p>
      <div class="row q-col-gutter-md items-end">
        <q-file class="col-12 col-sm-6" v-model="file" label="CSV file" accept=".csv" outlined dense></q-file>
        <q-input class="col-6 col-sm-3" v-model.number="days" type="number" min="1" max="28" label="Days ahead" outlined dense></q-input>
        <div class="col-6 col-sm-3"><q-btn color="primary" label="Predict" :loading="busy" :disable="!file" @click="run" class="full-width"></q-btn></div>
      </div>
      <q-banner v-if="error" class="bg-red-1 text-negative q-mt-md" rounded>{{ error }}</q-banner>
      <template v-if="totals.length">
        <q-table class="q-mt-lg" title="Total predicted sales per day (BRL)" :rows="totals" :columns="tcols" row-key="date" flat bordered dense hide-pagination :pagination="{rowsPerPage:0}"></q-table>
        <q-table class="q-mt-lg" title="Per category" :rows="rows" :columns="cols" row-key="key" flat bordered dense :pagination="{rowsPerPage:15}"></q-table>
      </template>
    </q-page></q-page-container>
  </q-layout>
</div>
<script src="https://cdn.jsdelivr.net/npm/vue@3.4.38/dist/vue.global.prod.js"></script>
<script src="https://cdn.jsdelivr.net/npm/quasar@2.16.9/dist/quasar.umd.prod.js"></script>
<script>
const app = Vue.createApp({
  data: () => ({ file: null, days: 7, busy: false, error: "", rows: [], totals: [], model: "__MODEL__", trained: "__TRAINED__",
    tcols: [{name:"date",label:"Date",field:"date",align:"left"},{name:"total",label:"Total",field:"total",align:"right"}],
    cols: [{name:"date",label:"Date",field:"date",align:"left",sortable:true},{name:"category",label:"Category",field:"category",align:"left",sortable:true},
           {name:"predicted_sales",label:"Predicted sales",field:"predicted_sales",align:"right",sortable:true}] }),
  methods: { async run() {
    this.busy = true; this.error = "";
    const fd = new FormData(); fd.append("file", this.file); fd.append("days", this.days);
    try {
      const r = await fetch("/api/predict", { method: "POST", body: fd }); const j = await r.json();
      if (!r.ok) throw new Error(j.error);
      this.rows = j.forecast.map(x => ({ ...x, key: x.date + x.category })); this.totals = j.totals;
    } catch (e) { this.error = e.message; this.rows = []; this.totals = []; }
    this.busy = false; } }
});
app.use(Quasar); app.mount("#q-app");
</script></body></html>"""


@app.get("/")
def index():
    return PAGE.replace("__MODEL__", BUNDLE["name"]).replace("__TRAINED__", BUNDLE["trained_until"])


@app.get("/health")
def health():
    return jsonify(status="ok", model=BUNDLE["name"], trained_until=BUNDLE["trained_until"],
                   categories=BUNDLE["categories"] + ["other"], holdout=BUNDLE["holdout"])


@app.get("/sample.csv")
def sample():
    return send_file(HERE / "sample_history.csv", mimetype="text/csv", as_attachment=True)


@app.post("/api/predict")
def predict():
    f = request.files.get("file")
    if f is None:
        return jsonify(error="Upload a CSV file in the form field 'file'."), 400
    try:
        days = int(request.form.get("days", 7))
        fc = forecast(to_panel(pd.read_csv(io.BytesIO(f.read()))), BUNDLE, days)
    except (ValueError, pd.errors.ParserError, UnicodeDecodeError) as e:
        return jsonify(error=str(e)), 400
    fc["date"] = fc.date.dt.strftime("%Y-%m-%d")
    totals = fc.groupby("date", as_index=False).predicted_sales.sum().round(2).rename(
        columns={"predicted_sales": "total"})
    return jsonify(model=BUNDLE["name"], forecast=fc.to_dict("records"), totals=totals.to_dict("records"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5066)
