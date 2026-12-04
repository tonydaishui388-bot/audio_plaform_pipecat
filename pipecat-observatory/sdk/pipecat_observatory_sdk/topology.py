"""Static topology discovery for Pipeline and nested ParallelPipeline graphs."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

_INTERNAL_CLASSES = frozenset({"PipelineSource", "PipelineSink", "RTVIProcessor"})
_ROLE_BY_CLASS = {
    "STTService": "stt",
    "TTSService": "tts",
    "LLMService": "llm",
    "PipelineSource": "internal",
    "PipelineSink": "internal",
    "RTVIProcessor": "internal",
}
_SERVICE_FIELDS = ("id", "label", "protocol", "address", "health_url")


def processor_node_id(processor: Any) -> str:
    return f"proc_{processor.id}"


def infer_role(processor_or_cls: Any) -> str:
    """Infer a node role from the class MRO, then from the class name."""
    cls = processor_or_cls if isinstance(processor_or_cls, type) else type(processor_or_cls)
    for base in cls.__mro__:
        role = _ROLE_BY_CLASS.get(base.__name__)
        if role is not None:
            return role
    lowered = cls.__name__.lower()
    if "inputtransport" in lowered or "transportinput" in lowered:
        return "transport_in"
    if "outputtransport" in lowered or "transportoutput" in lowered:
        return "transport_out"
    if "vad" in lowered:
        return "vad"
    if "aggregator" in lowered:
        return "aggregator"
    if "playbacksync" in lowered or lowered.endswith("sync") or "syncprocessor" in lowered:
        return "sync"
    if "router" in lowered:
        return "router"
    if "filter" in lowered:
        return "filter"
    if "tool" in lowered:
        return "tool"
    return "custom"


def is_internal_processor(processor_or_cls: Any) -> bool:
    cls = processor_or_cls if isinstance(processor_or_cls, type) else type(processor_or_cls)
    return any(base.__name__ in _INTERNAL_CLASSES for base in cls.__mro__)


def display_name_for(class_name: str) -> str:
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z0-9])|[A-Z]?[a-z0-9]+|[A-Z]+|[0-9]+", class_name)
    if parts and parts[-1] in {"Processor", "Service"} and len(parts) > 1:
        parts = parts[:-1]
    return " ".join(parts) if parts else class_name


def structural_kind(processor: Any) -> str:
    for base in type(processor).__mro__:
        if base.__name__ == "ParallelPipeline":
            return "parallel"
        if base.__name__ == "Pipeline":
            return "pipeline"
    return "leaf"


def make_node_payload(
    processor: Any,
    *,
    group_id: str | None,
    branch_index: int | None,
) -> dict:
    sample_rate = getattr(processor, "sample_rate", None)
    meta: dict[str, Any] = {}
    if isinstance(sample_rate, int) and not isinstance(sample_rate, bool):
        meta["sample_rate"] = sample_rate
    class_name = type(processor).__name__
    return {
        "id": processor_node_id(processor),
        "name": getattr(processor, "name", class_name),
        "display_name": display_name_for(class_name),
        "class_name": class_name,
        "role": infer_role(processor),
        "is_internal": is_internal_processor(processor),
        "group_id": group_id,
        "branch_index": branch_index,
        "external_service_id": None,
        "meta": meta,
    }


@dataclass
class _Node:
    payload: dict
    processor: Any


@dataclass
class _Fork:
    branches: list[list] = field(default_factory=list)


class TopologyGraph:
    """Mutable discovery result. ``to_payload`` is the protocol snapshot."""

    def __init__(self) -> None:
        self.groups: list[dict] = []
        self.nodes: list[dict] = []
        self.edges: list[dict] = []
        self.external_services: list[dict] = []
        self.node_ids: set[str] = set()
        self.edge_keys: set[tuple[str, str]] = set()
        self.container_ids: set[str] = set()
        self.known_processor_ids: set[int] = set()

    def add_edge(self, source: _Node, target: _Node, kind: str) -> None:
        source_id = source.payload["id"]
        target_id = target.payload["id"]
        if source_id == target_id or (source_id, target_id) in self.edge_keys:
            return
        self.edge_keys.add((source_id, target_id))
        self.edges.append(
            {
                "id": f"edge_{_id_suffix(source_id)}_{_id_suffix(target_id)}",
                "source_id": source_id,
                "target_id": target_id,
                "kind": kind,
            }
        )

    def to_payload(self) -> dict:
        return {
            "groups": [dict(group) for group in self.groups],
            "nodes": [copy.deepcopy(node) for node in self.nodes],
            "edges": [dict(edge) for edge in self.edges],
            "external_services": [dict(service) for service in self.external_services],
        }


def discover_topology(pipeline: Any, external_services: list | None = None) -> dict:
    """Return the protocol ``topology`` object for a pipeline root."""
    return build_topology(pipeline, external_services).to_payload()


def build_topology(pipeline: Any, external_services: list | None = None) -> TopologyGraph:
    """Walk ``pipeline`` and retain processor identity for later dynamic patches."""
    graph = TopologyGraph()
    items = _walk(pipeline, graph, group_id=None, branch_index=None)
    _link(items, graph)
    _bind_external_services(graph, external_services or [])
    return graph


def _walk(processor: Any, graph: TopologyGraph, *, group_id: str | None, branch_index: int | None) -> list:
    graph.known_processor_ids.add(processor.id)
    kind = structural_kind(processor)
    if kind == "parallel":
        graph.container_ids.add(processor_node_id(processor))
        group = {
            "id": f"grp_{processor.id}",
            "label": getattr(processor, "name", None) or type(processor).__name__,
            "kind": "parallel",
            "parent_group_id": group_id,
        }
        graph.groups.append(group)
        branches: list[list] = []
        for index, branch in enumerate(list(processor.processors)):
            graph.known_processor_ids.add(branch.id)
            graph.container_ids.add(processor_node_id(branch))
            items: list = []
            if structural_kind(branch) == "pipeline":
                for child in list(branch.processors):
                    items.extend(_walk(child, graph, group_id=group["id"], branch_index=index))
            else:
                items.extend(_walk(branch, graph, group_id=group["id"], branch_index=index))
            _link(items, graph)
            branches.append(items)
        return [_Fork(branches)]

    if kind == "pipeline":
        graph.container_ids.add(processor_node_id(processor))
        items = []
        for child in list(processor.processors):
            items.extend(_walk(child, graph, group_id=group_id, branch_index=branch_index))
        return items

    node = _Node(
        payload=make_node_payload(processor, group_id=group_id, branch_index=branch_index),
        processor=processor,
    )
    graph.nodes.append(node.payload)
    graph.node_ids.add(node.payload["id"])
    return [node]


def _ends(item: _Node | _Fork) -> tuple[list[_Node], list[_Node]]:
    if isinstance(item, _Node):
        return [item], [item]
    heads: list[_Node] = []
    tails: list[_Node] = []
    for branch in item.branches:
        if not branch:
            continue
        branch_heads, _ = _ends(branch[0])
        _, branch_tails = _ends(branch[-1])
        heads.extend(branch_heads)
        tails.extend(branch_tails)
    return heads, tails


def _link(items: list, graph: TopologyGraph) -> None:
    previous: list[_Node] | None = None
    for item in items:
        heads, tails = _ends(item)
        if previous:
            for source in previous:
                for target in heads:
                    graph.add_edge(source, target, "pipeline")
        previous = tails


def _bind_external_services(graph: TopologyGraph, services: list) -> None:
    public: list[dict] = []
    for item in services:
        raw = _as_mapping(item)
        if not raw or "id" not in raw:
            continue
        public.append({key: raw[key] for key in _SERVICE_FIELDS if key in raw})
        for node in graph.nodes:
            if not _service_binds(raw, node):
                continue
            node["external_service_id"] = raw["id"]
            if raw.get("protocol"):
                node["meta"]["protocol"] = raw["protocol"]
            if raw.get("address"):
                node["meta"]["endpoint"] = raw["address"]
    graph.external_services = public


def _service_binds(raw: dict, node: dict) -> bool:
    class_name = raw.get("bind_class_name", raw.get("processor_class"))
    name = raw.get("bind_name", raw.get("processor_name"))
    processor_id = raw.get("bind_processor_id", raw.get("processor_id"))
    if class_name is None and name is None and processor_id is None:
        return False
    if class_name is not None and node["class_name"] != class_name:
        return False
    if name is not None and node["name"] != name:
        return False
    if processor_id is not None and node["id"] not in {processor_id, f"proc_{processor_id}"}:
        return False
    return True


def _as_mapping(item: Any) -> dict:
    if isinstance(item, dict):
        return item
    if hasattr(item, "model_dump"):
        dumped = item.model_dump()
        if isinstance(dumped, dict):
            return dumped
    if hasattr(item, "__dict__"):
        return {key: value for key, value in vars(item).items() if not key.startswith("_")}
    return {}


def _id_suffix(node_id: str) -> str:
    return node_id[5:] if node_id.startswith("proc_") else node_id
