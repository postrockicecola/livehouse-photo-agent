# LumaKernel

![CI](https://github.com/postrockicecola/livehouse-photo-agent/actions/workflows/ci.yml/badge.svg)

**Learns which concert photos a photographer will deliver, from the ones they already delivered.**

A livehouse night leaves hundreds to thousands of near-identical frames, and about 3.5% get delivered. LumaKernel takes a card from ingest to export, and uses every past export as training data for ranking the next show.

The ground truth is one photographer's real archive: **37 shows, 66,056 frames, 2,297 delivered photos**. No synthetic data and no model-written labels.

---

## What the delivery record showed

I replayed the pipeline against what was actually delivered. Each show is ranked by a model trained only on earlier dates. Settings were chosen on shows before August 2026; the numbers below are the 14 shows after that (27,413 frames, 1,322 delivered).

**1. The VLM was looking at the wrong photos.** Across the 30 replayed shows, the VLM scored 831 frames and only 49 of the 1,980 delivered photos were among them (2.5%, when it saw 1.5% of all frames). On the holdout shows, letting the taste model choose the same number of frames would have covered **86 delivered photos instead of 35**.

**2. Taste is learnable, and the gain is modest.** In the Gallery's default view (one frame per burst), share of delivered moments found:

| Frames viewed | Pipeline score | Learned taste | Difference (95% CI) |
|---|---:|---:|---|
| top 5% | 33.5% | **36.9%** | +3.4 pts (1.1 to 5.9) |
| top 10% | 53.3% | **56.9%** | +3.6 pts (0.1 to 7.8) |
| top 20% | 76.6% | 76.3% | no difference |

Ranking every frame without folding bursts, the gain at 20% is +6.6 pts (2.8 to 10.8).

**3. The interface biases its own training data.** My first version let taste also pick the frame that represents each burst. It won without folding and lost by 5.9 pts with it. The Gallery only shows the pipeline's favourite of each burst, so that is the frame that gets exported. The shipped version splits the decision: taste orders the moments, the pipeline picks the frame.

Everything comes from one command and lands in [`reports/taste/replay.json`](reports/taste/replay.json), including per-show results:

```bash
python -m taste.replay --archive /path/to/Livehouse_Archive
```

---

## How it works

```mermaid
flowchart LR
    A[Card: RAW + previews] --> B[OpenCV gates]
    B --> C[Taste ranking]
    B --> D[VLM on a budget]
    C --> E[Gallery review]
    D --> E
    E --> F[Export]
    F -->|delivered or not| G[(Taste model)]
    G --> C
```

- **Labels** (`taste/labels.py`): a frame is positive if it was exported.
- **Features** (`taste/model.py`): CLIP embedding, pipeline score, sharpness, and how a frame compares with its burst neighbours.
- **Learning**: a ridge classifier. Each show adds one matrix to a running sum, so a new show needs no GPU training and no pass over old photos. Refitting on all 37 shows takes about a second once embeddings are cached.
- **Cost**: CLIP embedding runs at roughly 100 to 165 frames per second on an M4.

Rank a new show, then choose **我的口味** in the Gallery:

```bash
python -m taste.rank --archive /path/to/Livehouse_Archive --show 2026-12-05
```

### Limits

- One photographer. This shows the method works on this archive, not that the model transfers.
- Labels carry the exposure bias above. Removing it needs shows reviewed in random or capture order.
- The VLM coverage numbers mostly describe an older admission rule. Since November the pipeline sends about 20% of eligible frames to the VLM, and only one sizeable delivered show has used that rule so far.
- Taste drives Gallery order only. It does not choose VLM candidates in production yet.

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
