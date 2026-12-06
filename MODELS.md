# Detector models

GradeCast's grading starts with a detector that marks places on a cover that may be damaged
("proposals"). The rest of the pipeline describes, judges and grades those places. This page says where
the proposals can come from and how to bring a model of your own. No trained weights are published in
this repository.

## Three ways to get proposals

`PREMIUM_PROPOSAL_DETECTORS` (in `.env`, `DETECTORS`) chooses:

| Setting | Proposals come from | You need |
|---|---|---|
| `none` | Nowhere. No model is loaded and no place is marked; you mark defects yourself in the audit. | Nothing. |
| `rfdetr` | RF-DETR models in a model folder on this computer (below). | A model you trained. A GPU makes it much faster but is not required. |
| `remote` | A detection service, such as the hosted GradeCast one, with your subscription key. | `PREMIUM_REMOTE_DETECTOR_URL` and `PREMIUM_REMOTE_DETECTOR_KEY` (`DETECTOR_URL`, `DETECTOR_KEY` in `.env`). |

`remote` gives the same raw predictions a local model would, already held to the service's own floors,
so everything after detection runs the same code. It needs staged triage
(`PREMIUM_STAGED_TRIAGE_MODE=active`, the default in `docker-compose.yml`); the worker refuses to start
without it, or without the service's address and key. A photo the service refuses or cannot answer gives
no proposals for that view and the comic fails, instead of being graded as if it had no damage.

## The model folder

`PREMIUM_RFDETR_MODEL_DIRS` lists one or more folders, separated by commas. Each folder is either one
model or a folder of models, one per subfolder. In `docker-compose.yml` the worker reads
`/app/models`, which is the folder `MODEL_FOLDER` names in `.env` (`./models` by default).

```
models/
  tear_chip/                       one model that finds one family
    run_manifest.json
    checkpoint_best_regular.pth
  unified/                         one model with a head for all 14 families
    run_manifest.json
    checkpoint_best_total.pth
```

[`examples/model-folder`](examples/model-folder) has the two manifests above, without weights.

### `run_manifest.json`

| Field | Meaning |
|---|---|
| `backend` | `"rfdetr"`. Anything else is ignored. |
| `slot` | For a one-family model, the family it finds (one of the 14 below); otherwise a name. |
| `version` | Your name for this training run. The model's id is `<slot>:<version>`. |
| `model_variant` | `RFDETRMedium` or `RFDETRLarge`. |
| `best_checkpoint_path` | The checkpoint, relative to the manifest (default `checkpoint_best_regular.pth`). |
| `best_checkpoint_sha256` | The checkpoint's SHA-256. Required for a model with several families; checked before loading. |
| `best_metrics` | Validation scores; `val/mAP_50` must reach `PREMIUM_RFDETR_MIN_MAP50` (default 0.20) or the model is skipped. |
| `multi_class`, `num_classes`, `class_names`, `emit_classes` | For a model with several families: `num_classes` 14, `class_names` exactly the 14 families in the order below, and `emit_classes` the families it should hand on. |

The 14 families, in the order a multi-family model's head must use: `color_fading`, `corner_wear`,
`crease_bend`, `detached_cover`, `foxing`, `missing_piece`, `spine_issue`, `stain`, `staple_issue`,
`surface_wear`, `tape`, `tear_chip`, `water_damage`, `writing_marking`.

When a one-family model and a multi-family model both cover a family, the multi-family model serves it.

Checkpoints are tied to the version of the `rfdetr` library they were trained with. The worker uses
`rfdetr==1.5.2`; train and evaluate with the same version.

### Check a folder before you use it

```bash
docker compose run --rm --entrypoint python -v "$PWD/models:/app/models:ro" worker \
  scripts/check_model_folder.py /app/models
```

It lists each model the worker would load and each one it would skip, with the reason, without loading
any weights.

## Floors

The worker drops a proposed region whose best score is below a floor: `PREMIUM_MIN_REGION_SCORE` for
every family, or a per-family set from `impressable-node/app/config/region_score_floors.json` named by
`PREMIUM_REGION_SCORE_FLOORS`. That file holds no sets here, so the floors are neutral. Fit floors for
your own model on photos you have labelled and add them as a set. With `remote`, the service applies its
own floors and yours are not needed.

Floors matter for cost: every region that passes them goes to the describer and the judge. On one comic
(five photos) in November 2026, three home-trained models with neutral floors made 683 proposals and
1,545 model calls; the same photos through a detection service with fitted floors made 70 proposals and
141 calls.

## Running a detection service

`scripts/detector_service.py` serves the models in a model folder to other copies of GradeCast:
`POST /v1/detect` with a photo and its view, `GET /v1/usage`, `GET /health`. It needs
`DETECTOR_KEYS_FILE` and `DETECTOR_USAGE_DB`, and listens on `DETECTOR_SERVICE_PORT` (5040).
`scripts/detector_keys.py` issues keys (each shown once; only its hash is stored), lists them, revokes
them and sets a monthly allowance of photos. Every photo the models ran on is counted against its key and
month; a refused or failed photo is not.
