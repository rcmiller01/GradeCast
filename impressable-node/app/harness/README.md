# Comic Grader Agent Harness

The harness is a **stateful inspection runtime** that manages image analysis jobs through
explicit stages, specialist agent lanes, challenge gates, structured evidence, and human
review paths.

It is built inside the existing app as a new architectural slice, **without changing existing
grading behavior**. Migration follows a strangler-fig approach: the current app continues to
function while the harness is developed in parallel.

---

## Package Boundaries

| Package | Responsibility |
|---------|---------------|
| `harness.core` | Shared primitives, enums (JobState, FamilyBucket, TrustTier), guardrail helpers, constants |
| `harness.schemas` | Canonical contracts: JobRecord, EventRecord, DecisionRecord, FamilyResult, ReviewPacket, ToolTrace |
| `harness.runtime` | Job lifecycle, legal state transitions, stage coordination, checkpoint interfaces, retry policy |
| `harness.families` | Code-defined family subgraphs (detector / challenger / severity / result emitter per family bucket) |
| `harness.review` | Review packet creation, reviewer assignment, status transitions, canonicalization |
| `harness.persistence` | Repository/adapter interfaces for durable storage — jobs, events, decisions, family results, checkpoints |
| `harness.reporting` | Downstream report packaging, grading input packages, valuation input packages |

---

## Dependency Direction

```
harness.schemas  ◄──  harness.core
                 ◄──  harness.runtime
                 ◄──  harness.families
                 ◄──  harness.review
                 ◄──  harness.persistence
                 ◄──  harness.reporting
```

- `harness.schemas` is the foundation layer — all other packages may import it
- `harness.schemas` must NOT import from higher-level packages
- `harness.runtime` owns the workflow backbone and invokes family lane subgraphs
- `harness.persistence` is accessed via interfaces, never directly by route code

---

## Migration Context

This harness is a **major internal platform migration** within the existing repo, not a
greenfield product split. The rollout phases are:

1. **Document phase** — architecture, graph, contracts (complete)
2. **Skeleton phase** — job state model, schemas, event log, graph runtime (current)
3. **Parallel phase** — run harness path alongside current grading flow
4. **Limited activation** — enable for internal/premium/manual review workflows
5. **Primary path** — harness becomes the default grading runtime
6. **Legacy retirement** — old workflow retained only as fallback

---

## Premium VLM Model Stack

The premium harness uses local Ollama VLMs for crop-level describe and judge
calls. Current defaults:

```text
Describe primary:  nemotron3:33b
Describe fallback: qwen3.6:35b-mlx, qwen3-vl:32b, minimax-m3:cloud

Judge primary:     nemotron3:33b
Judge fallback:    qwen3.6:35b-mlx, qwen3-vl:32b,
                   qwen3-vl:235b-instruct-cloud, qwen3-vl:235b-cloud,
                   minimax-m3:cloud
```

`qwen2.5vl:32b` is intentionally not in the active path after local CLIP /
vision-projector load failures. `gemma4:31b-mlx` is also excluded because the
installed tag did not advertise vision capability. `minimax-m3:cloud` is kept
as a multimodal fallback for both describe and judge calls. Ollama crop calls clamp
context and batch with `PREMIUM_OLLAMA_NUM_CTX=4096` and
`PREMIUM_OLLAMA_NUM_BATCH=128` so long-context VLM tags do not reserve their
full KV cache for small JSON crops.

---

## Reference Documents

All architecture specs live in `docs/Refactor_docs/`:

- `comic_harness_architecture_docs.md` — full architecture overview
- `harness_runtime_state_graph_spec.md` — state machine spec
- `canonical_job_schema_spec.md` — job record schema
- `event_and_decision_ledger_schema_spec.md` — event/decision schema
- `family_result_schema_spec.md` — family result schema
- `review_packet_schema_spec.md` — review packet schema
- `graph_subgraph_package_structure_spec.md` — this package structure spec
- `family_rubric_spine_defects_spec.md` — spine defects rubric
- `family_rubric_corner_edge_wear_spec.md` — corner/edge wear rubric
- `family_rubric_stain_discoloration_spec.md` — stain/discoloration rubric
