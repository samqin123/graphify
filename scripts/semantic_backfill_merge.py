#!/usr/bin/env python3
from __future__ import annotations

import argparse
import glob
import json
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from graphify.analyze import god_nodes, surprising_connections, suggest_questions
from graphify.build import build_from_json
from graphify.cluster import cluster, score_all
from graphify.detect import detect
from graphify.export import to_html, to_json
from graphify.report import generate

VALID_FILE_TYPES = {"code", "document", "image", "paper", "rationale"}
EXT_MAP = {
    "md": "document", "txt": "document", "json": "document", "html": "document", "htm": "document",
    "docx": "document", "pdf": "paper", "py": "code", "js": "code", "ts": "code", "tsx": "code",
    "jsx": "code", "jpg": "image", "jpeg": "image", "png": "image", "gif": "image", "webp": "image",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
PDF_EXTS = {".pdf"}


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _dump(path: Path, payload: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _norm_file_type(node: dict) -> str:
    ft = node.get("file_type")
    typ = node.get("type")
    if ft in VALID_FILE_TYPES:
        return ft
    if isinstance(ft, str):
        key = ft.lower().lstrip(".")
        if key in EXT_MAP:
            return EXT_MAP[key]
    if isinstance(typ, str):
        key = typ.lower()
        if key in {"script", "code", "module", "function", "class"}:
            return "code"
        if key in {"image", "scan", "screenshot"}:
            return "image"
    sf = node.get("source_file")
    if isinstance(sf, str):
        ext = Path(sf).suffix.lower().lstrip(".")
        if ext in EXT_MAP:
            return EXT_MAP[ext]
    return "document"


def _normalize_node(node: dict) -> dict:
    node = deepcopy(node)
    sf = node.get("source_file")
    if isinstance(sf, list):
        node["source_file"] = sf[0] if sf else None
        node.setdefault("attributes", {})
        if isinstance(node["attributes"], dict):
            node["attributes"]["source_file_aliases"] = sf[1:]
    node["file_type"] = _norm_file_type(node)
    return node


def _normalize_edge(edge: dict) -> dict:
    edge = deepcopy(edge)
    sf = edge.get("source_file")
    if isinstance(sf, list):
        edge["source_file"] = sf[0] if sf else None
    return edge


def _rebuild_outputs(out: Path, detect_info: dict, extraction: dict, corpus_path: str) -> dict:
    G = build_from_json(extraction)
    communities = cluster(G)
    cohesion = score_all(G, communities)
    gods = god_nodes(G)
    surprises = surprising_connections(G, communities)
    labels = {}
    for cid, nids in communities.items():
        names = []
        for nid in nids[:3]:
            label = G.nodes[nid].get("label", nid)
            if label not in names:
                names.append(label)
        labels[cid] = " / ".join(names[:3]) if names else f"Community {cid}"
    questions = suggest_questions(G, communities, labels)
    analysis = {
        "communities": {str(k): v for k, v in communities.items()},
        "cohesion": {str(k): v for k, v in cohesion.items()},
        "gods": gods,
        "surprises": surprises,
        "questions": questions,
    }
    _dump(out / ".graphify_analysis.json", analysis)
    _dump(out / ".graphify_labels.json", {str(k): v for k, v in labels.items()})
    report = generate(
        G, communities, cohesion, labels, gods, surprises, detect_info,
        {"input": extraction.get("input_tokens", 0), "output": extraction.get("output_tokens", 0)},
        corpus_path, suggested_questions=questions,
    )
    (out / "GRAPH_REPORT.md").write_text(report, encoding="utf-8")
    to_json(G, communities, str(out / "graph.json"))
    if G.number_of_nodes() <= 5000:
        to_html(G, communities, str(out / "graph.html"), community_labels=labels)
    return {"nodes": G.number_of_nodes(), "edges": G.number_of_edges(), "communities": len(communities)}


def _semantic_coverage_files(semantic: dict) -> set[str]:
    files = set()
    by_file: dict[str, list[dict]] = defaultdict(list)
    for node in semantic.get("nodes", []):
        sf = node.get("source_file")
        if isinstance(sf, str):
            by_file[sf].append(node)
    for sf, nodes in by_file.items():
        non_coverage = [n for n in nodes if not str(n.get("id", "")).startswith(("coverage_", "coverage_fix_"))]
        if non_coverage:
            files.add(sf)
    return files


def _detected_file_list(detect_info: dict) -> list[str]:
    files = []
    for arr in detect_info.get("files", {}).values():
        files.extend(arr)
    return sorted(set(files))


def _plan_chunks(targets: list[str]) -> list[dict]:
    buckets = defaultdict(list)
    for f in targets:
        p = Path(f)
        bucket = p.parts[1] if len(p.parts) > 2 else "<root>"
        buckets[bucket].append(f)

    chunks: list[list[str]] = []
    root = sorted(buckets.pop("<root>", []))
    imgs = [f for f in root if Path(f).suffix.lower() in IMAGE_EXTS]
    pdfs = [f for f in root if Path(f).suffix.lower() in PDF_EXTS]
    others = [f for f in root if f not in imgs and f not in pdfs]
    for arr, size in ((pdfs, 6), (imgs, 10), (others, 6)):
        for i in range(0, len(arr), size):
            chunks.append(arr[i:i + size])
    for bucket, arr in sorted(buckets.items()):
        arr = sorted(arr)
        size = 10 if bucket == "history" else 6
        for i in range(0, len(arr), size):
            chunks.append(arr[i:i + size])
    chunks = sorted(chunks, key=lambda c: c[0])
    return [{"chunk": i + 1, "files": chunk} for i, chunk in enumerate(chunks)]


def plan_mode(raw_root: Path, out: Path, targets_file: Path, chunk_plan_file: Path) -> dict:
    detect_info = detect(raw_root)
    _dump(out / ".graphify_detect.json", detect_info)
    semantic = _load(out / ".graphify_semantic.json") if (out / ".graphify_semantic.json").exists() else {"nodes": [], "edges": []}
    detected = _detected_file_list(detect_info)
    covered = _semantic_coverage_files(semantic)
    targets = [f for f in detected if f not in covered]
    targets_file.write_text("\n".join(targets), encoding="utf-8")
    chunk_plan = _plan_chunks(targets)
    _dump(chunk_plan_file, chunk_plan)
    summary = {
        "detected_files": len(detected),
        "semantic_covered_files": len(covered),
        "target_files": len(targets),
        "chunk_count": len(chunk_plan),
        "target_file_types": dict(Counter(Path(f).suffix.lower() or "<noext>" for f in targets)),
    }
    _dump(out / "semantic_backfill_plan_audit.json", {"summary": summary, "targets": targets, "chunks": chunk_plan})
    return summary


def _apply_coverage_fix(semantic: dict, detect_info: dict) -> int:
    existing = {n.get("source_file") for n in semantic.get("nodes", []) if isinstance(n.get("source_file"), str)}
    added = 0
    for kind, files in detect_info.get("files", {}).items():
        file_type = {"document": "document", "paper": "paper", "image": "image", "code": "code", "video": "document"}.get(kind, "document")
        for f in files:
            if f in existing:
                continue
            semantic.setdefault("nodes", []).append({
                "id": f"coverage_fix_{abs(hash(f))}",
                "label": Path(f).stem,
                "file_type": file_type,
                "source_file": f,
                "source_location": "coverage_fix_after_merge",
                "source_url": None,
                "captured_at": None,
                "author": None,
                "contributor": None,
            })
            existing.add(f)
            added += 1
    return added


def merge_mode(out: Path, chunks_glob: str, chunk_plan_file: Path, corpus_path: str) -> dict:
    detect_info = _load(out / ".graphify_detect.json")
    semantic = _load(out / ".graphify_semantic.json")
    ast = _load(out / ".graphify_ast.json") if (out / ".graphify_ast.json").exists() else {"nodes": [], "edges": [], "hyperedges": []}
    plan = {int(x["chunk"]): x["files"] for x in _load(chunk_plan_file)} if chunk_plan_file.exists() else {}

    chunk_paths = sorted(glob.glob(chunks_glob))
    replace_files = set()
    chunk_audit = []
    new_nodes, new_edges, new_hyper = [], [], []

    for path_str in chunk_paths:
        path = Path(path_str)
        raw = _load(path)
        chunk_num = int(path.stem.split("_")[-1])
        declared = list(raw.get("source_files") or [])
        if not declared:
            vals = []
            for item in raw.get("nodes", []) + raw.get("edges", []):
                sf = item.get("source_file")
                if isinstance(sf, str):
                    vals.append(sf)
            declared = sorted(set(vals))
        if declared:
            replace_files.update(declared)
        chunk_audit.append({
            "chunk": chunk_num,
            "planned_files": plan.get(chunk_num, []),
            "declared_source_files": declared,
            "replace_mode": bool(declared),
            "nodes": len(raw.get("nodes", [])),
            "edges": len(raw.get("edges", [])),
        })
        new_nodes.extend(_normalize_node(n) for n in raw.get("nodes", []))
        new_edges.extend(_normalize_edge(e) for e in raw.get("edges", []))
        new_hyper.extend(raw.get("hyperedges", []))

    kept_nodes = [n for n in semantic.get("nodes", []) if n.get("source_file") not in replace_files]
    kept_edges = [e for e in semantic.get("edges", []) if e.get("source_file") not in replace_files]

    merged_nodes, seen = [], set()
    for node in kept_nodes + new_nodes:
        node_id = node.get("id")
        if not isinstance(node_id, str) or node_id in seen:
            continue
        seen.add(node_id)
        merged_nodes.append(node)

    merged_semantic = {
        "nodes": merged_nodes,
        "edges": kept_edges + new_edges,
        "hyperedges": semantic.get("hyperedges", []) + new_hyper,
        "input_tokens": semantic.get("input_tokens", 0),
        "output_tokens": semantic.get("output_tokens", 0),
    }
    coverage_fix_added = _apply_coverage_fix(merged_semantic, detect_info)
    _dump(out / ".graphify_semantic.json", merged_semantic)

    seen = {n["id"] for n in ast.get("nodes", []) if isinstance(n.get("id"), str)}
    extract_nodes = list(ast.get("nodes", []))
    for node in merged_semantic["nodes"]:
        node_id = node.get("id")
        if isinstance(node_id, str) and node_id not in seen:
            seen.add(node_id)
            extract_nodes.append(node)

    merged_extract = {
        "nodes": extract_nodes,
        "edges": ast.get("edges", []) + merged_semantic["edges"],
        "hyperedges": merged_semantic.get("hyperedges", []),
        "input_tokens": merged_semantic.get("input_tokens", 0),
        "output_tokens": merged_semantic.get("output_tokens", 0),
    }
    _dump(out / ".graphify_extract.json", merged_extract)

    stats = _rebuild_outputs(out, detect_info, merged_extract, corpus_path=corpus_path)
    detected = set(_detected_file_list(detect_info))
    source_files = {n.get("source_file") for n in merged_semantic.get("nodes", []) if isinstance(n.get("source_file"), str)}
    audit = {"summary": {
        "chunk_count": len(chunk_paths),
        "replace_files": len(replace_files),
        "coverage_fix_added": coverage_fix_added,
        "missing_from_graph": len(detected - source_files),
        **stats,
    }, "chunks": chunk_audit}
    _dump(out / "semantic_backfill_merge_audit.json", audit)
    return audit["summary"]


def main() -> None:
    ap = argparse.ArgumentParser(description="Single-entry helper for incremental semantic backfill planning + merge")
    ap.add_argument("--mode", choices=["plan", "merge", "all"], default="all")
    ap.add_argument("--raw", default="raw", help="Corpus root to detect from")
    ap.add_argument("--graphify-out", default="graphify-out")
    ap.add_argument("--targets-file", default="graphify-out/.graphify_standard_targets.txt")
    ap.add_argument("--chunk-plan", default="graphify-out/.graphify_standard_chunks.json")
    ap.add_argument("--chunks-glob", default="graphify-out/.graphify_standard_chunk_*.json")
    ap.add_argument("--corpus-path", default=".", help="Path string written into GRAPH_REPORT.md")
    args = ap.parse_args()

    raw_root = Path(args.raw)
    out = Path(args.graphify_out)
    targets_file = Path(args.targets_file)
    chunk_plan_file = Path(args.chunk_plan)

    result = {}
    if args.mode in {"plan", "all"}:
        result["plan"] = plan_mode(raw_root, out, targets_file, chunk_plan_file)
    if args.mode in {"merge", "all"}:
        result["merge"] = merge_mode(out, args.chunks_glob, chunk_plan_file, corpus_path=args.corpus_path)
    print(json.dumps(result if len(result) > 1 else next(iter(result.values()), {}), ensure_ascii=False))


if __name__ == "__main__":
    main()
