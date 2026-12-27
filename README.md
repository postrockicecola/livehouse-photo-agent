# LumaKernel

![CI](https://github.com/postrockicecola/livehouse-photo-agent/actions/workflows/ci.yml/badge.svg)

**Learns which concert photos a photographer will deliver, from the ones they already delivered.**

A livehouse night leaves hundreds to thousands of near-identical frames, and about 3.5% get delivered. LumaKernel takes a card from ingest to export, and uses every past export as training data for ranking the next show.

The ground truth is one photographer's real archive: **37 shows, 66,056 frames, 2,297 delivered photos**. No synthetic data and no model-written labels.

---

## What the delivery record showed

I replayed the pipeline against what was actually delivered. Each show is ranked by a model trained only on earlier dates. Settings were chosen on shows before August 2026; the numbers below are the 14 shows after that (27,413 frames, 1,322 delivered).

**1. The VLM was looking at the wrong photos.** Across the 30 replayed shows, the VLM scored 831 frames and only 49 of the 1,980 delivered photos were among them (2.5%, when it saw 1.5% of all frames).

**2. Taste now picks what the VLM sees.** I replayed the current admission rule, which spends about 20% of frames, with and without taste. Both arms make exactly the same number of VLM calls:

| Admitted to the VLM | Heuristic order | Learned taste | Difference (95% CI) |
|---|---:|---:|---|
| Delivered moments (any frame of the burst) | 50.3% | **55.1%** | +4.8 pts (1.6 to 8.0) |
| The exact delivered frame | 32.4% | 33.2% | not significant |

It helped on 11 of 14 shows. As a Gallery sort, the same model finds 2.9 pts more delivered moments in the top 5% of frames (0.1 to 5.7). By the top 10% the gain is no longer significant, and at 20% it is gone.

**3. The interface biases its own training data.** My first version let taste also pick the frame that represents each burst. It won without folding and lost by 5.9 pts with it. The Gallery only shows the pipeline's favourite of each burst, so that is the frame that gets exported. The shipped version splits the decision: taste orders the moments, the pipeline picks the frame.

Both reports are reproducible and include per-show results: [`admission.json`](reports/taste/admission.json) and [`replay.json`](reports/taste/replay.json).

```bash
python -m taste.admission_replay --archive /path/to/Livehouse_Archive
python -m taste.replay --archive /path/to/Livehouse_Archive
```

---

## How it works

```mermaid
flowchart LR
    A[Card: RAW + previews] --> B[OpenCV gates]
    B --> C[Taste ranking]
    C --> D[VLM on a budget]
    D --> E
    E --> F[Export]
    F -->|delivered or not| G[(Taste model)]
    G --> C
```

- **Labels** (`taste/labels.py`): a frame is positive if it was exported.
- **Features** (`taste/model.py`): CLIP embedding, pipeline score, sharpness, and how a frame compares with its burst neighbours.
- **Learning**: a ridge classifier. Each show adds one matrix to a running sum, so a new show needs no GPU training and no pass over old photos. Refitting on all 37 shows takes about a second once embeddings are cached.
- **Cost**: CLIP embedding runs at roughly 100 to 165 frames per second on an M4.

Train once, and again after exporting a show. Every analysis then uses the model to choose VLM candidates:

```bash
python -m taste.train --archive /path/to/Livehouse_Archive
```

Only the quality lane, 80% of the budget, follows taste. The rest still goes to coverage, ambiguous and random frames, so the model keeps seeing photos it would not have picked. With no model, or if scoring fails, admission falls back to the heuristic order. Turn it off with `stage3_gating.candidate_selection.taste.enabled`.

To sort an analyzed show in the Gallery, rank it and choose **我的口味**:

```bash
python -m taste.rank --archive /path/to/Livehouse_Archive --show 2026-12-05
```

### Limits

- One photographer. This shows the method works on this archive, not that the model transfers.
- Labels carry the exposure bias above. Removing it needs shows reviewed in random or capture order.
- The gain on VLM candidates is a replay against past exports. It has not yet been measured on a show that was shot, admitted by taste, reviewed and delivered.
- The holdout shows have now been used for more than one comparison. The next honest test needs new shows.

---

## The engineering underneath

A show takes minutes to hours to process on one machine, so the workflow has to survive crashes and slow models.

| Part | What it does | Start reading |
|---|---|---|
| Durable jobs | SQLite owns job state and Celery carries only a `job_id`. Atomic claims stop a stale worker from overwriting a newer run | `services/job_executor.py` |
| Bounded inference | Priority queue with backpressure, primary to fallback routing, every attempt recorded | `inference/` |
| Vision pipeline | OpenCV gates, fast aesthetic score, then VLM | `services/processor/` |
| Gallery and assistant | Review, film looks, RAW-paired export, and a LangGraph assistant limited to real session files | `web/app/gallery/`, `services/agent/` |
| Ingest | Go SD-card import with atomic copies | `cmd/ingest/` |

Scope is a single machine and one user. It is not a multi-tenant platform.

<details>
<summary><strong>Earlier evaluations</strong></summary>

These came before the delivery replay and use weaker labels.

- `selection_v1`: 250 frozen, human-reviewed frames with defect categories. The full pipeline **fails** its own release gate: 82% technical-defect recall against a 96% target, and 2% semantic-defect recall against 90%. See `reports/eval/selection_v1/`.
- `golden_apr_jul_2026`: 250 frames whose labels started as Qwen-VL output and were then reviewed, so agreement with it is partly circular.
- `golden_core` (retired): VLM Spearman 0.36. Two-stage gating used 6.4% of the VLM calls and kept 6% of keepers, which is no better than chance. See `reports/eval/two_stage_gating.json`.

Report provenance and known gaps: [`reports/eval/meta.json`](reports/eval/meta.json).

</details>

---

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

1. Edit `configs/livehouse.yaml` — `paths.source_dir`, `model.*`, optional `model.use_inference_layer`.
2. Full stack: `./start_all.sh` (or `./deploy/up.sh up --build`).
3. Pipeline-only (no job / Infra timeline):  
   `python run_pipeline.py --config configs/livehouse.yaml --source-dir "<previews>" --no-serve`
4. Open: Next.js <http://127.0.0.1:3000> · FastAPI <http://127.0.0.1:8080> · Infra `/infra`

---

## Configuration

| Area | Where |
|------|-------|
| Paths, thresholds, VLM / inference toggle | `configs/livehouse.yaml` |
| Celery broker / backend | `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` |
| Worker pool label | `LIVEHOUSE_EXECUTOR_CLASS` (default `general`) |
| GPU telemetry | `LUMA_GPU_TELEMETRY_PATH` |
| Brain DB / archive | `LUMA_BRAIN_DB`, `LUMA_ARCHIVE_ROOT` |
| Agent runtime | `LIVEHOUSE_AGENT_RUNTIME` (default LangGraph) |

Secrets stay in `.env` (git-ignored). See `.env.example`.

---

Onboarding notes (中文): [`docs/PROJECT_GUIDE.txt`](docs/PROJECT_GUIDE.txt) · Platform boundaries: [`docs/PLATFORM_SCOPE.txt`](docs/PLATFORM_SCOPE.txt)

[MIT](LICENSE) © postrockicecola
