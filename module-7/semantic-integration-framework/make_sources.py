"""Build the three raw data sources in sources/ (run once before pipeline.py).

1. CSV file       sources/countries_of_the_world.csv   Kaggle fernandol/countries-of-the-world, copied as is
2. Relational DB  sources/world_cities.db              Kaggle juanmah/world-cities (simplemaps), loaded into SQLite
                                                       as two normalised tables, country and city
3. XML            sources/wb_countries.xml             World Bank API v2 country list
                  sources/wb_indicators_2024.xml       World Bank API v2 population and GDP per capita for 2024

The sources are kept raw on purpose. Name variants, comma decimals, square miles, padded text and
World Bank aggregate rows are all resolved later in the mappings, not here.

Run: python make_sources.py   (needs kagglehub and requests; public Kaggle data needs no login)
"""
import csv
import shutil
import sqlite3
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

HERE = Path(__file__).parent
SRC = HERE / "sources"
SRC.mkdir(exist_ok=True)
WB = "https://api.worldbank.org/v2"
YEAR = 2024
INDICATORS = {"SP.POP.TOTL": "Population, total", "NY.GDP.PCAP.CD": "GDP per capita (current US$)"}


def get(url, **params):
    """GET with retries; the World Bank API sometimes times out."""
    for attempt in range(5):
        try:
            r = requests.get(url, params=params, timeout=90)
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            if attempt == 4:
                raise
            time.sleep(5 * (attempt + 1))


def kaggle_file(dataset, name):
    import kagglehub
    return Path(kagglehub.dataset_download(dataset)) / name


def make_csv():
    shutil.copy(kaggle_file("fernandol/countries-of-the-world", "countries of the world.csv"),
                SRC / "countries_of_the_world.csv")


def make_db():
    db = SRC / "world_cities.db"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE country (
            iso3  TEXT PRIMARY KEY,
            iso2  TEXT,
            name  TEXT NOT NULL
        );
        CREATE TABLE city (
            city_id     INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            name_ascii  TEXT,
            latitude    REAL,
            longitude   REAL,
            admin_name  TEXT,
            capital     TEXT,              -- primary, admin, minor or empty
            population  INTEGER,
            iso3        TEXT NOT NULL REFERENCES country(iso3)
        );""")
    with open(kaggle_file("juanmah/world-cities", "worldcities.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    countries = {r["iso3"]: (r["iso3"], r["iso2"], r["country"]) for r in rows}
    con.executemany("INSERT INTO country VALUES (?,?,?)", sorted(countries.values()))
    con.executemany("INSERT INTO city VALUES (?,?,?,?,?,?,?,?,?)", [
        (int(r["id"]), r["city"], r["city_ascii"], float(r["lat"]), float(r["lng"]), r["admin_name"],
         r["capital"], int(float(r["population"])) if r["population"] else None, r["iso3"]) for r in rows])
    con.commit()
    print("world_cities.db:", con.execute("select count(*) from country").fetchone()[0], "countries,",
          con.execute("select count(*) from city").fetchone()[0], "cities")
    con.close()


def make_xml():
    (SRC / "wb_countries.xml").write_bytes(get(f"{WB}/country", per_page=400))
    # one XML file with both indicators: the API answers one indicator per call, so the two answers are merged
    ns = "http://www.worldbank.org"
    ET.register_namespace("wb", ns)
    root = ET.Element(f"{{{ns}}}indicators", {"date": str(YEAR)})
    for code in INDICATORS:
        for rec in ET.fromstring(get(f"{WB}/country/all/indicator/{code}", date=YEAR, per_page=400)):
            root.append(rec)
    ET.ElementTree(root).write(SRC / f"wb_indicators_{YEAR}.xml", encoding="utf-8", xml_declaration=True)
    print("World Bank XML:", len(root), "indicator records")


if __name__ == "__main__":
    make_csv()
    make_db()
    make_xml()
