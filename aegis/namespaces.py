"""Centralized RDF namespace management for Aegis.

Every module that needs to produce or consume ontology IRIs imports from here
instead of performing ad-hoc string manipulation.
"""

from __future__ import annotations

from rdflib import Namespace, URIRef

AEGIS = Namespace("http://aegis.dev/ontology#")

PREFIX_MAP: dict[str, Namespace] = {
    "aegis": AEGIS,
}


def resolve_prefixed_iri(prefixed: str) -> URIRef:
    """Resolve a prefixed name to a full IRI.

    >>> resolve_prefixed_iri("aegis:FinancialAction")
    rdflib.term.URIRef('http://aegis.dev/ontology#FinancialAction')
    """
    if ":" not in prefixed:
        raise ValueError(f"Expected prefixed IRI (e.g. 'aegis:Foo'), got: {prefixed!r}")

    prefix, local = prefixed.split(":", 1)
    ns = PREFIX_MAP.get(prefix)
    if ns is None:
        raise ValueError(f"Unknown prefix {prefix!r} in {prefixed!r}")

    return ns[local]


def to_prefixed(uri: URIRef | str) -> str:
    """Convert a full IRI back to prefixed notation.

    >>> to_prefixed("http://aegis.dev/ontology#FinancialAction")
    'aegis:FinancialAction'
    """
    uri_str = str(uri)
    for prefix, ns in PREFIX_MAP.items():
        ns_str = str(ns)
        if uri_str.startswith(ns_str):
            return f"{prefix}:{uri_str[len(ns_str) :]}"
    return uri_str
