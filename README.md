# Luma

![CI](https://github.com/postrockicecola/livehouse-photo-agent/actions/workflows/ci.yml/badge.svg)

A system that does the first pass over concert photos.

One night at a livehouse is often more than a thousand frames, and about 3.5% of them get delivered. Luma imports the card, filters the photos, sends some of them to a vision model for scoring, and shows the result in a gallery. The photographer makes the final picks there and exports them.

It is a personal project for one user and runs on one Mac. Demo: <https://livehouse-photo-agent.vercel.app/>

## Choosing what the vision model sees

Running the vision model (VLM) on every photo is too slow, so something has to choose. The first version used hand-written rules. The current one uses a small model trained on photos that were already delivered. The two were compared on past shows.

The data is one photographer's archive: 37 shows, 66,056 frames, 2,297 delivered photos. Each show is scored by a model trained only on earlier shows. Settings were chosen on shows before August 2026. The table covers the 14 shows after that (27,413 frames, 1,322 delivered). Both methods make 5,394 VLM calls.

| Delivered photos that reached the VLM | Rules | Trained model | Difference (95% CI) |
|---|---:|---:|---|
| Any frame from the same burst | 50.3% | 55.1% | +4.8 points (1.6 to 8.0) |
| The exact delivered frame | 32.4% | 33.2% | not significant |

The trained model did better on 11 of the 14 shows.

Two other findings:

- **Before this change, the VLM mostly saw photos that were never delivered.** Across 30 past shows it scored 831 frames. Only 49 of the 1,980 delivered photos were among them.
- **The gallery affects the training data.** It shows one frame per burst, so that frame is the one that tends to get exported. When the trained model also chose that frame, results in the gallery view got worse by 5.9 points. It now only orders the bursts, and the older scoring picks the frame.

What this does not show:

- The data comes from one photographer. It has not been tested on anyone else's photos.
- The comparison is a replay of past shows. It has not been measured on a new show from shooting to delivery.
- These 14 shows have been looked at more than once, so the next test needs new ones.

Per-show results are in [`admission.json`](reports/taste/admission.json) and [`replay.json`](reports/taste/replay.json). To run the comparison again:

```bash
python -m taste.admission_replay --archive /path/to/Livehouse_Archive
python -m taste.replay --archive /path/to/Livehouse_Archive
```

## How it works

```mermaid
flowchart LR
    A[Import RAW + previews] --> B[OpenCV checks]
    B --> C[Trained model orders photos]
    C --> D[VLM scores some of them]
    D --> E[Pick in the gallery]
    E --> F[Export]
    F -->|next training run| C
```

The trained model is a ridge classifier. Its inputs are CLIP embeddings, the pipeline score, sharpness, and how a frame compares with the rest of its burst. A photo counts as positive if it was exported. Once the embeddings are cached, refitting on all 37 shows takes about a second.

It decides 80% of the VLM budget. The other 20% goes to borderline photos, random ones, and a spread across the show, so the VLM also sees photos the model would not have chosen. If there is no model, or scoring fails, the rules take over.

```bash
# train, and again after exporting a show
python -m taste.train --archive /path/to/Livehouse_Archive

# order one show, then choose 我的口味 in the gallery
python -m taste.rank --archive /path/to/Livehouse_Archive --show 2026-12-05
```

## Running the jobs

A show takes from a few minutes to a few hours, and things fail along the way.

| Part | What it does | Code |
|---|---|---|
| Jobs | Job state is in SQLite and Celery only carries the job id. A job can be claimed again after a crash, and an old worker cannot overwrite a newer run | `services/job_executor.py` |
| VLM calls | A priority queue with a limit on concurrent calls. It rejects new requests when full and switches to a backup model on errors | `inference/` |
| Photo pipeline | OpenCV checks, a fast aesthetic score, then the VLM | `services/processor/` |
| Trained model | Labels, features, training, replay | `taste/` |
| Gallery | Review, film looks, export with matching RAW files | `web/app/gallery/` |
| Import | Copies the SD card, written in Go | `cmd/ingest/` |

SQLite and the in-process queue keep this to one machine. There is no multi-user support.

<details>
<summary><strong>Earlier evaluations</strong></summary>

These are older than the comparison above and their labels are less reliable.

- `selection_v1`: 250 frozen, human-reviewed frames with defect categories. The full pipeline **fails** its own release gate: 82% technical-defect recall against a 96% target, and 2% semantic-defect recall against 90%. See `reports/eval/selection_v1/`.
- `golden_apr_jul_2026`: 250 frames whose labels started as Qwen-VL output and were then reviewed, so agreement with it is partly circular.
- `golden_core` (retired): VLM Spearman 0.36. Two-stage gating used 6.4% of the VLM calls and kept 6% of keepers, which is no better than chance. See `reports/eval/two_stage_gating.json`.

Report provenance and known gaps: [`reports/eval/meta.json`](reports/eval/meta.json).

</details>

## Quick start

**Requires:** Python 3.10+, Redis, Node 18+, Ollama (or compatible VLM HTTP API).  
**Optional:** Go ingest, exiftool, macOS `powermetrics`.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# if API host/port differs:
cp web/.env.example web/.env.local
```

1. Edit `configs/livehouse.yaml`: `paths.source_dir`, `model.*`.
2. Full stack: `./start_all.sh` (or `./deploy/up.sh up --build`).
3. Pipeline-only (no job / Infra timeline):  
   `python run_pipeline.py --config configs/livehouse.yaml --source-dir "<previews>" --no-serve`
4. Open: Next.js <http://127.0.0.1:3000> · FastAPI <http://127.0.0.1:8080> · Infra `/infra`

## Configuration

| Area | Where |
|------|-------|
| Paths, thresholds, VLM / inference toggle | `configs/livehouse.yaml` |
| Celery broker / backend | `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` |
| Worker pool label | `LIVEHOUSE_EXECUTOR_CLASS` (default `general`) |
| GPU telemetry | `LUMA_GPU_TELEMETRY_PATH` |
| Brain DB / archive | `LUMA_BRAIN_DB`, `LUMA_ARCHIVE_ROOT` |
| Chat assistant (off by default) | `NEXT_PUBLIC_CHAT_DOCK=1` in `web/.env.local` |

Secrets stay in `.env` (git-ignored). See `.env.example`.

Onboarding notes (中文): [`docs/PROJECT_GUIDE.txt`](docs/PROJECT_GUIDE.txt) · Platform boundaries: [`docs/PLATFORM_SCOPE.txt`](docs/PLATFORM_SCOPE.txt)

[MIT](LICENSE) © postrockicecola
