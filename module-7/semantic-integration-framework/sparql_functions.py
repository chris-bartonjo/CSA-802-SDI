"""Custom SPARQL function used by the validation queries (registered with rdflib).

fn:nameKey(?name) turns a name into a comparison key: accents removed, lower case, letters only.
"Brasília" and "Brasilia" give the same key, so a query can tell a spelling difference from a real one.
Import this module before running the queries (pipeline.py and app.py do).
"""
import re
import unicodedata

from rdflib import Literal, URIRef
from rdflib.plugins.sparql.operators import register_custom_function

NAME_KEY = URIRef("http://example.org/cdo/fn#nameKey")


def name_key(value):
    s = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().lower()
    return Literal(re.sub(r"[^a-z]", "", s))


register_custom_function(NAME_KEY, name_key, override=True)
