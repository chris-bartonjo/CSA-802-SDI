"""SPARQL explorer for the integrated knowledge graph (used for the demonstration video).

Loads output/inferred.ttl (made by pipeline.py) and serves
  /                 the Quasar page (static/index.html)
  /api/summary      pipeline numbers from output/summary.json
  /api/queries      the saved queries in queries/
  /api/sparql       POST {"query": "..."} -> {"columns": [...], "rows": [[...]], "ms": n}

Run: python app.py   then open http://127.0.0.1:5077
"""
import json
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from rdflib import Graph

import sparql_functions  # noqa: F401  (registers fn:nameKey used by query 03)

HERE = Path(__file__).resolve().parent
app = Flask(__name__, static_folder=str(HERE / "static"))
GRAPH = Graph().parse(HERE / "output" / "inferred.ttl")


def saved_queries():
    out = []
    for q in sorted((HERE / "queries").glob("*.rq")):
        text = q.read_text(encoding="utf-8")
        title = next((l.split(":", 1)[1].strip() for l in text.splitlines() if l.startswith("# title:")), q.stem)
        purpose = " ".join(l.split(":", 1)[1].strip() if l.startswith("# purpose:") else l[1:].strip()
                           for l in text.splitlines()
                           if l.startswith("# purpose:") or l.startswith("#          "))
        body = "\n".join(l for l in text.splitlines() if not l.startswith("#")).strip()
        out.append({"file": q.name, "title": title, "purpose": purpose, "query": body})
    return out


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/summary")
def summary():
    data = json.loads((HERE / "output" / "summary.json").read_text())
    data["loaded_triples"] = len(GRAPH)
    return jsonify(data)


@app.get("/api/queries")
def queries():
    return jsonify(saved_queries())


@app.post("/api/sparql")
def sparql():
    text = (request.get_json(silent=True) or {}).get("query", "")
    t = time.perf_counter()
    try:
        res = GRAPH.query(text)
        rows = [["" if v is None else str(v) for v in row] for row in res]
        return jsonify({"columns": [str(v) for v in res.vars], "rows": rows,
                        "ms": round((time.perf_counter() - t) * 1000)})
    except Exception as e:  # show query errors on the page instead of failing
        return jsonify({"error": str(e)}), 400


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5077)
