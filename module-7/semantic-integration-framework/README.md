# Semantic Data Integration Framework for Multi-Source Data

Three heterogeneous sources about countries and cities are mapped to one OWL ontology, reasoned over,
validated and queried with SPARQL.

| Source | Format | Content |
|---|---|---|
| `sources/countries_of_the_world.csv` | CSV | 227 countries from the CIA World Factbook (undated). Names only, no codes. |
| `sources/world_cities.db` | SQLite (relational) | Tables `country` and `city`, 241 countries and 50,250 cities with ISO3 keys. |
| `sources/wb_countries.xml`, `sources/wb_indicators_2024.xml` | XML | World Bank API v2 country list (with aggregates) and 2024 population and GDP per capita. |

**Demo video:** [demo/demo.mp4](demo/demo.mp4) (93 seconds, captions, no sound).

## How it works

```
make_sources.py      builds the three raw sources (Kaggle via kagglehub, World Bank API)
resolve_names.py     entity resolution: CSV country names -> ISO3 (mappings/country_names.csv)
mappings/            RML for the CSV and XML, R2RML for SQLite, functions.py for cleaning (RML-FNML)
ontology/cdo.ttl     Country Data Ontology (OWL), also saved as cdo.owl (RDF/XML) for Protégé
pipeline.py          Morph-KGC mapping -> ontology -> OWL 2 RL reasoning (owlrl) -> SHACL -> SPARQL
shapes/              SHACL shapes checked with pySHACL
queries/             10 SPARQL queries: 7 validation checks and 3 sample questions
app.py, static/      SPARQL explorer (Flask + Quasar) used in the video
record_demo.cjs      records the demo video headless with Playwright and ffmpeg
output/              integrated.ttl, inferred.ttl, shacl_report.txt, query_results.md, summary.json
```

## Run

```sh
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python make_sources.py        # optional, the sources are already in sources/
python pipeline.py            # about 10 seconds
python app.py                 # http://127.0.0.1:5077
```

The video: `npm i playwright-core` and then `CHROMIUM=/path/to/chromium node record_demo.cjs` while the app runs.

## Results (from `output/summary.json`)

- The mappings give CSV 5,345, XML 4,466 and SQLite 20,495 triples. Merged on shared IRIs (overlapping triples
  count once) and with the ontology, the integrated graph holds 29,616 triples for 245 countries,
  2,796 cities and 1,299 observations.
- OWL 2 RL reasoning adds 11,225 triples. The defined class `CapitalCity` goes from 0 to 250 members. No inconsistency.
- SHACL finds 2 violations (Palestine has two CSV areas, Western Sahara has no ISO3 code in a coded source)
  and 28 warnings (territories with no World Bank record).
- The CSV column `Area (sq. mi.)` actually holds km². Summed as km² it gives 135.8 million km², under Earth's
  148.94 million km² of land. Read as square miles it would be 351.7 million km² (query 09).
- 25 groups of cities in the database share a copied population figure, for example Kagira and Kimunyu in Kenya (query 10).

See `output/query_results.md` for every query result.

## Notes

- Morph-KGC 2.10.0 escapes the wrong column when a mapping function returns a literal. `mappings/morph_patch.py`
  fixes this at run time without changing the installed package.
- owlrl slows down sharply on literal values, so the reasoner gets the ontology and the resource links only.
  Literal rules (datatypes, ranges, single values) are checked by SHACL.
- Query 03 uses the custom SPARQL function `fn:nameKey` from `sparql_functions.py` (rdflib only).

## Data credits

- Countries of the World, Kaggle (fernandol), from the CIA World Factbook.
- World Cities, Kaggle (juanmah), simplemaps World Cities Basic, CC BY 4.0.
- World Bank Open Data API v2, CC BY 4.0.
