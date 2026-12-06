# Family Knowledge Cards v1

This directory contains the locked v1 family knowledge-card contract for the
next premium audit/training batch.

## Files

- `family_knowledge_cards_v1.json` is the locked card set.
- `family_knowledge_card.schema.json` is the structural JSON Schema for v1.

## Purpose

Family knowledge cards replace loose prompt notes with a versioned source of
truth for:

- VLM defect-family verification packets.
- Allowed VLM response fields and enums.
- Family definitions, positive cues, negative cues, impostors, and review
  triggers.
- Internal `Score(S)` deduction points for the next batch.
- Training/export hints such as hard negatives and preferred proposal sources.

These cards are runtime-adjacent, but they do not change production grading
until a later integration explicitly wires them into the VLM prompt builder and
grade engine.

## Relationship To Dataset Cards

Family knowledge cards define what each defect family means and how the VLM
should respond for an individual candidate.

Dataset knowledge cards should later define where a dataset came from, which
family-card version it used, how labels were created, class distributions,
known label ambiguity, and locked eval/provenance metadata.

## Score Model

The v1 card set uses an internal 1000-point `Score(S)` model inspired by TAG's
public score/grade separation:

1. Start at `1000`.
2. Add each accepted defect's negative point deduction.
3. Clamp to `0`.
4. Map the result to `Grade(X)` bands from the card set.

For this batch, the score is an audit/training label and calibration signal.
The public production grade remains unchanged until a separate promotion step.

## VLM Packet Contract

Each VLM packet should include:

- Candidate evidence: id, view, bbox, candidate class, family id, confidence,
  source, and crop artifact id.
- The matching family card fields: definition, cues, impostors, severity axes,
  allowed subtypes, allowed impostor hypotheses, deduction points, and review
  triggers.
- The `vlm_defect_verification.v1` response schema listed in the card set.

The VLM must return one JSON object only. `deduction_points_suggested` must be
one of the active family card's severity deductions or `0` for rejected/not
applicable candidates.

## Validation

Run this before using the cards in a batch:

```bash
python3 scripts/validate_family_knowledge_cards.py
```

The validator checks that:

- the card set is locked,
- all current 16 defect classes are covered exactly once,
- the VLM response contract stays intact,
- `Score(S)` bands cover `0..1000` without gaps,
- severity deductions are present and monotonic for every family,
- each family card has non-empty cues, impostors, review triggers, and training
  notes.
