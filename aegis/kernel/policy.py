"""Authoritative compiler and immutable, collision-free artifacts."""

from uuid import UUID

from rdflib import BNode, Graph, URIRef
from rdflib.namespace import RDF

from aegis.compiler import DSLParseError, compile_dsl, parse_dsl


def compile_artifact(source: str, rule_id: UUID, version: int, concepts=None) -> str:
    policies = parse_dsl(source, tenant_concepts=concepts or [])
    if len(policies) != 1:
        raise DSLParseError("A rule must contain exactly one policy")
    graph = Graph().parse(
        data=compile_dsl(source, tenant_concepts=concepts or []), format="turtle"
    )
    shape_type = URIRef("http://www.w3.org/ns/shacl#NodeShape")
    prefix = f"urn:aegis:rule:{rule_id}:v{version}:"
    roots = set(graph.subjects(RDF.type, shape_type))
    mapping = {node: URIRef(prefix + str(i)) for i, node in enumerate(sorted(roots, key=str))}
    # Blank nodes become globally unique within the version, so combining artifacts is safe.
    blank_nodes = {node for triple in graph for node in triple if isinstance(node, BNode)}
    mapping.update({node: URIRef(prefix + "node:" + str(node)) for node in blank_nodes})
    result = Graph()
    for triple in graph:
        result.add(tuple(mapping.get(node, node) for node in triple))
    return result.serialize(format="turtle")
