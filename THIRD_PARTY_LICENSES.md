# Third-party licences

What GradeCast's code depends on that is licensed by someone else, and what each licence asks of us.
Written 12 Nov 2026 from the licence texts and pages named in each row (alpha plan M3, item 3.8);
open questions settled 5 Dec 2026 by taking the stricter reading of each. It is not legal advice.

GradeCast's own code is AGPL-3.0. Data and model weights below are not covered by that licence: each
keeps its own.

## Data and models

| What | Where GradeCast uses it | Licence | What it asks of us | Source and notes |
|---|---|---|---|---|
| Grand Comics Database data | The key-issue list, `impressable-node/app/config/gcd_key_issues.json`, worked out from a GCD data copy and shipped with the server. | CC BY-SA 4.0 | Credit the Grand Comics Database and link comics.org; link the licence; say the data was adapted; share the adapted data under CC BY-SA 4.0. The file states its source, licence and how it was made. The collection list, the one page that shows keys, gives the credit line under any list with a key: adapted from GCD data, linking comics.org and the licence. | comics.org states: all portions of the Grand Comics Database, except where noted otherwise, are copyrighted by the GCD and licensed under CC BY-SA 4.0. Both comics.org and docs.comics.org block automated reading, so this was taken from the site's text as quoted in search results on 12 Nov; confirm in a browser. "Grand Comics Database" is marked as a trademark there. |
| DINOv3 ViT-S/16 (`facebook/dinov3-vits16-pretrain-lvd1689m`) | Two optional stages of the grading worker, both off by default: the reference-anomaly stage (`DINO_REFERENCE_ANOMALY_ENABLED`; it also needs clean reference covers, whose fetching is off) and the staged visual triage head (runs only when `PREMIUM_STAGED_TRIAGE_HEAD_PATH` names a trained head). Neither runs: the live worker sets neither (read 12 Nov) and nor do the repository's compose files. The weights are downloaded from Hugging Face, not shipped. | DINOv3 License (Meta) | Commercial use is allowed. If the weights or a model made from them are given to anyone else: include a copy of the licence and, in Meta's own copy of the text, show "Built with DINOv3" on a website, interface or documentation. No military or warfare use and other trade-control limits; no reverse engineering; Meta may change the terms; the licence ends if you sue Meta over the materials; California law. | Read 12 Nov at ai.meta.com/resources/models-and-libraries/dinov3-license (dated 14 Aug 2025) and github.com/facebookresearch/dinov3 LICENSE.md (19 Aug 2025). **The two texts differ**: only Meta's page has the "Built with DINOv3" duty. GradeCast follows the stricter one. |
| RF-DETR (`rfdetr` 1.5.2) and its Medium and Large pretrained weights | The detectors: the private defect models are fine-tuned from RF-DETR Medium and Large. The package is a dependency; no weights ship in this repository. | Apache-2.0 | Keep the licence and notices when redistributing the code or weights. The fine-tuned weights stay private. | Read 12 Nov: github.com/roboflow/rf-detr README and LICENSE: Nano to Large detection and all segmentation sizes are Apache-2.0. XLarge, 2XLarge, Atto, Femto and Pico (the `rfdetr[plus]` package) are under Roboflow's Platform Model License 1.0, whose commercial self-hosting needs a paid add-on; GradeCast uses none of them. Not settled: whether the Large checkpoint of the 1.5.x releases (the docs call an older one a "legacy Large release") carried the same terms. |
| Roboflow Universe datasets CGC_Comics, CBCS_Comics and PGX_Comics, by Vinayak Shanawad | Training data for the slab-label field detector (merged and re-split; `data/slabs/`, not in the public repository). | CC BY 4.0 each | Credit the author and link the datasets and the licence wherever the data is shared; say it was changed. A model trained on it carries the credit too. | Read 12 Nov on universe.roboflow.com/vinayak-shanawad/cgc_comics, /cbcs_comics and /pgx_comics. |
| Ultralytics YOLO (`ultralytics`, `ultralytics-thop`) | The fallback detector path and some training tools. | AGPL-3.0 | The same licence as GradeCast's code, so the code side is compatible. Weights published by Ultralytics are under their licence too; none ship here. | Package metadata, 12 Nov. |

## Code libraries

| Part | What was checked | Result |
|---|---|---|
| API and worker code (Python) | All 206 packages installed in the API environment, by their package metadata, 12 Nov. | Permissive (MIT, BSD, Apache-2.0 and alike), except paramiko, pi_heif and psycopg2-binary (LGPL) and ultralytics (AGPL-3.0). All fit an AGPL-3.0 program. The GPU worker image adds packages that were not checked one by one. |
| Web app (`impressable-pwa`) | The 14 runtime packages and their dependencies, by their `package.json`, 12 Nov. | MIT and ISC, plus the Inter and JetBrains Mono fonts (`@fontsource`, OFL-1.1, each package carries its licence). Five fonts are bundled as Latin subsets in `impressable-pwa/src/assets/fonts/`: Space Grotesk, Instrument Sans, IBM Plex Mono, Bangers and Alfa Slab One, all OFL-1.1; `OFL.txt` there gives each one's copyright line and the licence. |
| Android app | The libraries in `mobile/android/gradle/libs.versions.toml`. | AndroidX, Compose, CameraX, WorkManager, DataStore, kotlinx, Retrofit and OkHttp: Apache-2.0. JUnit (EPL-1.0) and Robolectric (MIT) are used in tests only and do not ship in the app. |
| iOS app | `Package.swift`. | No outside packages. |

OFL-1.1 asks that the licence text goes with font files that are redistributed, and that a changed font
does not use the original's reserved name. Two of the bundled fonts have one: "Alfa Slab" and "Plex".

## Services (terms of use, not code licences)

OpenRouter and the model providers behind it (Google's Gemini today), the Jev text router, Cloudflare and a
mail provider are used as services. Their terms of service apply to how GradeCast uses them and are not
covered here.

## Duties and how each is met

Done 12 Nov: the web's GCD credit line links CC BY-SA 4.0 and says the key list is adapted from GCD data;
the OFL-1.1 text with each font's copyright line sits beside the bundled fonts.

1. If the hosted service ever turns on either DINOv3 stage, show "Built with DINOv3" on its about or
   credits page. Neither is on today.
2. Credit Vinayak Shanawad's three datasets in the slab-label model's record.
3. Confirm the GCD licence text on comics.org in a browser.
4. Settled 5 Dec 2026 by taking the stricter reading, with no lawyer's read: (a) DINOv3 is treated as
   needing the "Built with DINOv3" credit wherever its weights or a model made from them reach anyone
   (item 1). (b) The RF-DETR Large checkpoint's terms concern only the private hosted models, never this
   repository, which ships no weights; they are rechecked before a Large-based model is served to others.
   (c) The slab-label model carries the dataset credit (item 2). (d) The Latin subsets of Alfa Slab One
   and IBM Plex Mono keep their names, as Google Fonts and Fontsource serve them; if that is ever
   questioned they are renamed or replaced by the full font files.

The app icon is a stand-in drawn with the Arial Black font installed with macOS
(`impressable-pwa/scripts/make_stand_in_icon.py`); the font itself is not in the repository. It is to be
replaced by real artwork.
