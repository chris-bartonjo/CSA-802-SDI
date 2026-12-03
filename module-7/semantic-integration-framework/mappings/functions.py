"""Functions called from the RML mappings (RML-FNML), loaded by Morph-KGC as user-defined functions.

Each function cleans or links one value while it is being mapped, so the raw sources stay untouched.
Returning None means "no value", and Morph-KGC then skips that triple.
`udf` is injected by Morph-KGC when it loads this file.
"""
import csv
import re
import unicodedata
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

# Morph-KGC runs this file with exec(), so __file__ may be missing; the pipeline always runs from the project root
ROOT = Path(globals().get("__file__", "mappings/functions.py")).resolve().parent.parent
BASE = "http://example.org/cdo/"
F = "http://example.org/cdo/fn#"
WB_INDICATORS = {"SP.POP.TOTL": "POP_TOTAL", "NY.GDP.PCAP.CD": "GDP_PC_USD"}


@lru_cache(maxsize=1)
def _crosswalk():
    with open(ROOT / "mappings" / "country_names.csv", encoding="utf-8") as f:
        return {r["source_name"]: r["iso3"] for r in csv.DictReader(f) if r["iso3"]}


@lru_cache(maxsize=1)
def _wb_countries():
    ns = {"wb": "http://www.worldbank.org"}
    root = ET.parse(ROOT / "sources" / "wb_countries.xml").getroot()
    return {c.get("id") for c in root.findall("wb:country", ns)
            if c.findtext("wb:region", namespaces=ns).strip() != "Aggregates"}


def _clean(text):
    if text is None:
        return None
    text = str(text).strip()
    return text or None


def _slug(text):
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def _number(text):
    """'48,0' -> 48.0 ; '700' -> 700.0 ; '' -> None (the CSV uses a comma as the decimal mark)."""
    text = _clean(text)
    return None if text is None else float(text.replace(",", "."))


@udf(fun_id=F + "trim", text=F + "text")
def trim(text):
    return _clean(text)


@udf(fun_id=F + "decimalComma", text=F + "text")
def decimal_comma(text):
    n = _number(text)
    return None if n is None else repr(n)


@udf(fun_id=F + "areaKm2", text=F + "text")
def area_km2(text):
    """CSV column 'Area (sq. mi.)'. The header says square miles but the values are already square kilometres
    (Kenya 582,650 and Rwanda 26,338 are their areas in km2). A first version multiplied by 2.59. Query 09 exposed
    it, because the converted areas added up to far more than all the land on Earth. The value is now kept as is."""
    n = _number(text)
    return None if n is None else f"{n:.1f}"


@udf(fun_id=F + "countryFromName", name=F + "name")
def country_from_name(name):
    """Entity resolution: a CSV country name -> the shared country IRI through the reviewed crosswalk."""
    iso3 = _crosswalk().get(_clean(name) or "")
    return BASE + "country/" + iso3 if iso3 else None


@udf(fun_id=F + "factbookRegion", text=F + "text")
def factbook_region(text):
    text = _clean(text)
    return BASE + "region/factbook/" + _slug(text) if text else None


@udf(fun_id=F + "titleCase", text=F + "text")
def title_case(text):
    """'SUB-SAHARAN AFRICA    ' -> 'Sub-Saharan Africa' ; keeps short words such as '&' and 'EX.' readable."""
    text = _clean(text)
    return None if text is None else " ".join(w.capitalize() if w.isalpha() or "-" in w else w.lower()
                                               for w in text.split()).replace("Ex.", "ex.")


@udf(fun_id=F + "factbookObservation", name=F + "name", indicator=F + "indicator", value=F + "value")
def factbook_observation(name, indicator, value):
    """One observation IRI per CSV row and indicator, or None when the row is unlinked or the value is blank."""
    if country_from_name(name) is None or _clean(value) is None:
        return None
    return f"{BASE}obs/factbook/{_slug(_clean(name))}/{indicator}"


@udf(fun_id=F + "wbCountry", iso3=F + "iso3")
def wb_country(iso3):
    """World Bank code -> country IRI, or None for aggregates such as 'Sub-Saharan Africa' or 'World'."""
    iso3 = _clean(iso3)
    return BASE + "country/" + iso3 if iso3 in _wb_countries() else None


@udf(fun_id=F + "wbObservation", iso3=F + "iso3", code=F + "code", year=F + "year")
def wb_observation(iso3, code, year):
    if wb_country(iso3) is None:
        return None
    return f"{BASE}obs/worldbank/{_clean(iso3)}/{WB_INDICATORS[code]}/{_clean(year)}"


@udf(fun_id=F + "wbIndicator", code=F + "code")
def wb_indicator(code):
    return BASE + "indicator/" + WB_INDICATORS[code]
