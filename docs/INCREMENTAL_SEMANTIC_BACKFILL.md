# Incremental semantic backfill: current gap and proposed flow

## What graphify already supports today

graphify already has **incremental detection** and **incremental code rebuilds**:

- `graphify watch <path>` watches a folder
- code changes trigger AST-only rebuilds immediately
- doc / paper / image changes write a `needs_update` flag
- semantic cache avoids re-processing unchanged files during a full skill-driven run

So the project is **not missing incremental support entirely**.

## What is still missing

What does not yet exist as a stable CLI-level flow is:

1. detect *only* new / missing semantic files
2. run LLM extraction *only* on those files
3. merge the new semantic results back into the existing graph
4. preserve file coverage even when a chunk is partial or malformed
5. produce an explicit merge audit

Today, this logic mostly lives in the agent skill orchestration layer rather than in a dedicated terminal command.

## Why this matters

In mixed corpora, users often see:

- `detect` already sees the new files
- but `graph.json` / `GRAPH_REPORT.md` are still stale
- or some new files enter only as weak coverage placeholders

This is especially noticeable for:

- screenshots
- scanned PDFs
- docx exports
- nested `raw/` subdirectories

## Design direction

A future CLI command could look like:

```bash
graphify semantic-backfill <path> [--targets-file file.txt]
```

Suggested phases:

1. **plan**
   - detect files
   - compare with semantic coverage
   - emit target list + chunk plan

2. **extract**
   - run standard semantic extraction on target chunks
   - require strict output schema

3. **merge**
   - replace old nodes when `source_file` attribution is reliable
   - append when attribution is partial
   - preserve coverage for every detected file

4. **audit**
   - replaced files
   - appended files
   - unresolved files
   - malformed chunks

## Output contract needed for chunk workers

The main blocker is inconsistent chunk JSON.

Recommended strict schema:

```json
{
  "nodes": [],
  "edges": [],
  "hyperedges": [],
  "input_tokens": 0,
  "output_tokens": 0
}
```

And every node / edge should have a single-string `source_file`.

Auxiliary metadata like:

- `chunk_id`
- `source_files`
- `summary`
- `confidence_notes`

should live in a sidecar audit file, not the primary extraction JSON.

## Local helper

This fork includes a single-entry local helper:

- `scripts/semantic_backfill_merge.py`

It currently supports:

```bash
# detect target files + write chunk plan
python scripts/semantic_backfill_merge.py --mode plan --raw raw

# merge finished chunk JSONs back into graphify-out/
python scripts/semantic_backfill_merge.py --mode merge --raw raw

# do both (useful after chunk JSONs already exist)
python scripts/semantic_backfill_merge.py --mode all --raw raw
```

What it does **not** do yet:

- it does not run the LLM extraction itself
- it assumes chunk JSONs were produced elsewhere
- it is intentionally a fork-side utility, not yet wired into the official CLI
