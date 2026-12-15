"""Conservative target indexing and lazy SHACL artifact assembly."""

from time import perf_counter

from rdflib import Graph, URIRef
from rdflib.namespace import RDFS

from aegis.kernel.constraints import SH, shape_closure
from aegis.namespaces import AEGIS, resolve_prefixed_iri


def action_closure(action_types, ontology):
    known = set(ontology.subjects(RDFS.subClassOf)) | set(ontology.objects(None, RDFS.subClassOf))
    result, pending = set(), []
    for item in action_types:
        try:
            cls = resolve_prefixed_iri(item)
        except Exception:
            return None
        if cls == AEGIS.Action or cls not in known:
            return None
        pending.append(cls)
    if not pending:
        return None
    while pending:
        cls = pending.pop()
        if cls in result:
            continue
        result.add(cls)
        pending.extend(ontology.objects(cls, RDFS.subClassOf))
    return result


def effective_classes(action_types, ontology, data_graph):
    classes = action_closure(action_types, ontology)
    if classes is not None:
        # RDFS validation also infers classes from materialized property domains.
        pending = [
            domain for _, pred, _ in data_graph for domain in ontology.objects(pred, RDFS.domain)
        ]
        while pending:
            domain = pending.pop()
            if domain in classes:
                continue
            classes.add(domain)
            pending.extend(ontology.objects(domain, RDFS.subClassOf))
    return classes


def select_manifest(manifest, action_types, ontology, data_graph, phase="input"):
    classes = effective_classes(action_types, ontology, data_graph)
    properties = {str(pred) for _, pred, _ in data_graph}
    selected = []
    for item in manifest:
        ir = item.get("normalized")
        if not ir or classes is None:
            selected.append(item)
            continue
        if any(
            phase in root.get("phases", ["input", "output"])
            and (
                any(URIRef(cls) in classes for cls in root["classes"])
                or any(prop in properties for prop in root["subjects_of"])
            )
            for root in ir["roots"]
        ):
            selected.append(item)
    return selected, "uncertain_classification" if classes is None else None


class SelectiveValidationMixin:
    """Used by the kernel validator; standalone SDK validation stays compatible."""

    def configure_registry(self, manifest, loader):
        self.constraint_manifest = manifest
        self.constraint_loader = loader

    async def select_constraints(self, classified, data_graph, phase):
        """Swap in the selected shapes and return this request's selection provenance.

        The validator is shared per tenant, so the result is returned to the caller rather
        than stored on ``self``, where a concurrent request could overwrite it.
        """
        if not hasattr(self, "constraint_manifest"):
            return {}
        started = perf_counter()
        selected, fallback = select_manifest(
            self.constraint_manifest,
            classified.action_types,
            self._ontology_graph,
            data_graph,
            phase,
        )
        graph = Graph()
        artifacts = await self.constraint_loader(selected)
        for artifact in artifacts:
            graph += Graph().parse(data=artifact, format="turtle")
        graph += getattr(self, "legacy_snapshot_graph", Graph())
        self._runtime_shapes_graph = graph
        self._rebuild_shapes_graph()
        selection = {
            "phase": phase,
            "eligible_count": len(self.constraint_manifest),
            "selected_count": len(selected),
            "fallback_reason": fallback,
            "selection_ms": (perf_counter() - started) * 1000,
            "selected": [{"id": item["rule_id"], "version": item["version"]} for item in selected],
        }
        if getattr(self, "metrics", None) is not None:
            for kind in ("eligible", "selected"):
                self.metrics.constraint_selection_count.labels(phase=phase, kind=kind).observe(
                    selection[f"{kind}_count"]
                )
            self.metrics.constraint_selection_duration.labels(phase=phase).observe(
                selection["selection_ms"] / 1000
            )
            if fallback:
                self.metrics.constraint_selection_fallbacks.labels(reason=fallback).inc()
        # Restrict the legacy baseline too, retaining every referenced helper.
        if len(self._base_shapes_graph):
            classes = effective_classes(classified.action_types, self._ontology_graph, data_graph)
            if classes is not None:
                properties = {pred for _, pred, _ in data_graph}
                roots = {
                    s
                    for s, _, obj in self._base_shapes_graph.triples((None, SH.targetClass, None))
                    if obj in classes
                }
                roots |= {
                    s
                    for s, _, obj in self._base_shapes_graph.triples(
                        (None, SH.targetSubjectsOf, None)
                    )
                    if obj in properties
                }
                self._shapes_graph = shape_closure(self._base_shapes_graph, roots) + graph
                self._normalize_shape_strings()
        return selection
