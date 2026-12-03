"""Semantic integration pipeline: three heterogeneous sources -> one ontology-based knowledge graph.

Steps
1. Entity resolution   resolve_names.py links each CSV country name to an ISO3 code (mappings/country_names.csv)
2. Mapping             Morph-KGC runs the RML (CSV, XML) and R2RML (SQLite) mappings in mappings/
3. Ontology            ontology/cdo.ttl is loaded and also saved as RDF/XML (ontology/cdo.owl) for Protégé
4. Reasoning           OWL 2 RL closure with owlrl over the resource links (inverse properties,
                       defined classes, subclasses, domains and ranges)
5. Validation          SHACL shapes (shapes/cdo_shapes.ttl) with pySHACL, then the SPARQL checks in queries/
6. Output              output/integrated.ttl, output/inferred.ttl, output/shacl_report.txt,
                       output/query_results.md, output/summary.json

Run: python pipeline.py   (after python make_sources.py)
"""
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE)                      # mapping files use paths relative to the project folder
sys.path.insert(0, str(HERE / "mappings"))

import morph_kgc  # noqa: E402
import morph_patch  # noqa: E402
import owlrl  # noqa: E402
from pyshacl import validate  # noqa: E402
from rdflib import Graph, Literal, Namespace, RDF, OWL  # noqa: E402

import resolve_names  # noqa: E402
import sparql_functions  # noqa: E402,F401  (registers fn:nameKey)

CDO = Namespace("http://example.org/cdo#")
OUT = HERE / "output"
OUT.mkdir(exist_ok=True)

SOURCES = {
    "Factbook CSV": "[FactbookCSV]\nmappings = mappings/factbook_csv.rml.ttl\n",
    "World Bank XML": "[WorldBankXML]\nmappings = mappings/worldbank_xml.rml.ttl\n",
    "Cities SQLite DB": "[CitiesDB]\nmappings = mappings/cities_db.r2rml.ttl\n"
                        "db_url = sqlite:///sources/world_cities.db\n",
}
BASE_CONFIG = "[CONFIGURATION]\noutput_format = N-TRIPLES\nudfs = mappings/functions.py\nlogging_level = ERROR\n"


def step(msg):
    print(f"\n== {msg}")


def materialize():
    morph_patch.apply()
    data, counts = Graph(), {}
    for name, section in SOURCES.items():
        g = morph_kgc.materialize(BASE_CONFIG + section)
        counts[name] = len(g)
        data += g
        print(f"   {name:18} {len(g):>7,} triples")
    return data, counts


def count(g, cls):
    return len(set(g.subjects(RDF.type, cls)))


def run_queries(g):
    results = []
    for q in sorted((HERE / "queries").glob("*.rq")):
        text = q.read_text(encoding="utf-8")
        title = next((l.split(":", 1)[1].strip() for l in text.splitlines() if l.startswith("# title:")), q.stem)
        purpose = " ".join(l.split(":", 1)[1].strip() if l.startswith("# purpose:") else l[1:].strip()
                           for l in text.splitlines() if l.startswith(("# purpose:", "#          ")))
        meta = {"title": title, "purpose": purpose}
        res = g.query(text)
        cols = [str(v) for v in res.vars]
        rows = [[("" if v is None else str(v)) for v in row] for row in res]
        results.append({"file": q.name, "title": meta["title"], "purpose": meta["purpose"],
                        "columns": cols, "rows": rows})
        print(f"   {q.name:34} {len(rows):>4} rows")
    return results


def write_markdown(results):
    lines = ["# Query results", ""]
    for r in results:
        lines += [f"## {r['title']} ({r['file']})", "", r["purpose"], "",
                  "| " + " | ".join(r["columns"]) + " |", "|" + "---|" * len(r["columns"])]
        lines += ["| " + " | ".join(row) + " |" for row in r["rows"]] or ["| (no rows) |"]
        lines.append("")
    (OUT / "query_results.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    t0 = time.time()
    step("1. Entity resolution of CSV country names")
    resolve_names.main()

    step("2. Mapping the three sources to RDF (Morph-KGC, RML and R2RML)")
    data, counts = materialize()

    step("3. Loading the ontology")
    onto = Graph().parse(HERE / "ontology" / "cdo.ttl")
    onto.serialize(HERE / "ontology" / "cdo.owl", format="xml")
    print(f"   ontology {len(onto)} triples, {count(onto, OWL.Class)} classes; saved ontology/cdo.owl (RDF/XML)")
    g = onto + data
    for prefix, ns in onto.namespaces():
        g.bind(prefix, ns)
    g.serialize(OUT / "integrated.ttl", format="turtle")
    before = {"triples": len(g), "countries": count(g, CDO.Country), "cities": count(g, CDO.City),
              "observations": count(g, CDO.Observation), "capital_cities": count(g, CDO.CapitalCity)}
    print(f"   integrated graph {len(g):,} triples: {before['countries']} countries, {before['cities']:,} cities, "
          f"{before['observations']:,} observations")

    step("4. OWL 2 RL reasoning (owlrl)")
    t = time.time()
    # owlrl slows down sharply on literal values (it ran for over 10 minutes on the full graph), so the
    # reasoner gets the ontology and every triple whose object is a resource. Literal triples are added
    # back afterwards. Rules on literals (datatypes, ranges, one value only) are checked by SHACL instead.
    literals = Graph()
    for triple in g:
        if isinstance(triple[2], Literal):
            literals.add(triple)
    g -= literals
    g += onto
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=False).expand(g)
    for s, _, o in list(g.triples((None, OWL.sameAs, None))):   # drop the trivial "x sameAs x" triples
        if s == o:
            g.remove((s, OWL.sameAs, o))
    g += literals
    inconsistent = len(set(g.subjects(RDF.type, OWL.Nothing)))
    after = {"triples": len(g), "capital_cities": count(g, CDO.CapitalCity),
             "places": count(g, CDO.Place), "inconsistent_resources": inconsistent}
    print(f"   {len(g) - before['triples']:,} triples inferred in {time.time() - t:.0f}s; "
          f"CapitalCity members {before['capital_cities']} -> {after['capital_cities']}; "
          f"resources typed owl:Nothing (inconsistent): {inconsistent}")
    g.serialize(OUT / "inferred.ttl", format="turtle")

    step("5a. SHACL validation (pySHACL)")
    shapes = Graph().parse(HERE / "shapes" / "cdo_shapes.ttl")
    conforms, report_graph, report_text = validate(g, shacl_graph=shapes, inference="none", allow_warnings=True)
    (OUT / "shacl_report.txt").write_text(report_text, encoding="utf-8")
    SH = Namespace("http://www.w3.org/ns/shacl#")
    issues = {}
    for r in report_graph.subjects(RDF.type, SH.ValidationResult):
        sev = str(report_graph.value(r, SH.resultSeverity)).split("#")[-1]
        path = str(report_graph.value(r, SH.resultPath)).split("#")[-1].split("/")[-1]
        focus = str(report_graph.value(r, SH.focusNode)).rsplit("/", 1)[-1]
        issues.setdefault(f"{sev}: {path}", []).append(focus)
    shacl = {"conforms": bool(conforms),
             "issues": {k: {"count": len(v), "examples": sorted(v)[:8]} for k, v in sorted(issues.items())}}
    print(f"   conforms (warnings allowed): {conforms}")
    for k, v in shacl["issues"].items():
        print(f"   {k:28} {v['count']:>4}  e.g. {', '.join(v['examples'])}")

    step("5b. SPARQL validation and sample queries")
    results = run_queries(g)
    write_markdown(results)

    summary = {"source_triples": counts, "before_reasoning": before, "after_reasoning": after,
               "shacl": shacl, "seconds": round(time.time() - t0, 1)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (OUT / "query_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDone in {summary['seconds']}s. Results in output/")


if __name__ == "__main__":
    main()
