"""Entity resolution for country names: build mappings/country_names.csv.

The CSV source names countries but gives no code, while the World Bank XML and the city database both carry
ISO 3166 alpha-3 codes. Every CSV name is matched to an ISO3 code here, in three steps.

1. exact    the normalised name equals a normalised World Bank or city database name
2. alias    otherwise the name is in the reviewed alias list below (old names, short forms, other spellings)
3. none     no ISO3 code exists in either coded source; the row is kept but not linked

Normalising means lower case, accents removed, "&" read as "and", punctuation and the word "the" dropped and
the words sorted, so "Gambia, The" and "The Gambia" become the same key.

Run: python resolve_names.py   (writes mappings/country_names.csv and prints anything unmatched)
"""
import csv
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).parent
SRC = HERE / "sources"
OUT = HERE / "mappings" / "country_names.csv"
NS = {"wb": "http://www.worldbank.org"}

# Reviewed aliases: CSV name -> ISO3. Each one was checked by hand against the World Bank list.
ALIASES = {
    "Cape Verde": "CPV", "Congo, Repub. of the": "COG", "East Timor": "TLS", "Gaza Strip": "PSE",
    "West Bank": "PSE", "Macedonia": "MKD", "Micronesia, Fed. St.": "FSM", "Swaziland": "SWZ",
    "Virgin Islands": "VIR", "British Virgin Is.": "VGB",
    "Central African Rep.": "CAF", "Turks & Caicos Is": "TCA", "N. Mariana Islands": "MNP",
    "Czech Republic": "CZE", "Saint Helena": "SHN", "St Pierre & Miquelon": "SPM", "Falkland Islands": "FLK",
    "Western Sahara": "ESH", "Netherlands Antilles": None,
}
NOTES = {"Gaza Strip": "merged with West Bank into the World Bank entity PSE",
         "West Bank": "merged with Gaza Strip into the World Bank entity PSE",
         "Netherlands Antilles": "dissolved in 2010; no current ISO3 code"}


def norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ").replace("’", "'")
    words = [w for w in re.split(r"[^a-z]+", s) if w and w not in ("the", "of")]
    return " ".join(sorted(words))


def coded_names():
    names = {}
    root = ET.parse(SRC / "wb_countries.xml").getroot()
    for c in root.findall("wb:country", NS):
        if c.findtext("wb:region", namespaces=NS).strip() != "Aggregates":
            names[norm(c.findtext("wb:name", namespaces=NS))] = c.get("id")
    con = sqlite3.connect(SRC / "world_cities.db")
    for iso3, name in con.execute("SELECT iso3, name FROM country"):
        names.setdefault(norm(name), iso3)
    return names


def main():
    known = coded_names()
    with open(SRC / "countries_of_the_world.csv", encoding="utf-8") as f:
        csv_names = [r["Country"].strip() for r in csv.DictReader(f)]
    rows, unmatched = [], []
    for name in csv_names:
        if norm(name) in known and name not in NOTES:
            iso3, method = known[norm(name)], "exact"
        elif name in ALIASES:
            iso3, method = ALIASES[name], "alias" if ALIASES[name] else "none"
        else:
            iso3, method = None, "none"
            unmatched.append(name)
        rows.append({"source_name": name, "iso3": iso3 or "", "method": method, "note": NOTES.get(name, "")})
    OUT.parent.mkdir(exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["source_name", "iso3", "method", "note"])
        w.writeheader()
        w.writerows(rows)
    by = {m: sum(r["method"] == m for r in rows) for m in ("exact", "alias", "none")}
    print(f"{len(rows)} CSV names: {by}")
    spare = [n for n in ALIASES if n in csv_names and norm(n) in known and n not in NOTES]
    if spare:
        print("aliases not needed (exact match already):", spare)
    if unmatched:
        print("not matched and not in the alias list:", unmatched)


if __name__ == "__main__":
    main()
