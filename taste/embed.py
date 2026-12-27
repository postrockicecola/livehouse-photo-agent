"""Per-show CLIP embedding cache (local only; embeddings of real people stay off git)."""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from taste.labels import Show

logger = logging.getLogger(__name__)

BATCH = 128


def _device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    return "mps" if torch.backends.mps.is_available() else "cpu"


class ClipEncoder:
    """Same ViT-B-32/openai weights the Gallery search already uses."""

    def __init__(self) -> None:
        import open_clip

        self.device = _device()
        model, _, self.preprocess = open_clip.create_model_and_transforms(
            "ViT-B-32", pretrained="openai", force_quick_gelu=True
        )
        self.model = model.eval().to(self.device)

    def _load(self, path: Path):
        from PIL import Image, ImageOps

        try:
            with Image.open(path) as im:
                im.draft("RGB", (448, 448))  # JPEG DCT scaling: skips most of the decode
                return self.preprocess(ImageOps.exif_transpose(im).convert("RGB"))
        except OSError as exc:
            logger.warning("unreadable preview %s: %s", path, exc)
            return None

    def encode(self, paths: list[Path]) -> np.ndarray:
        """L2-normalised rows aligned with ``paths``; unreadable files become all-zero rows."""
        import torch

        chunks = []
        with ThreadPoolExecutor(8) as pool, torch.inference_mode():
            for i in range(0, len(paths), BATCH):
                loaded = list(pool.map(self._load, paths[i : i + BATCH]))
                out = np.zeros((len(loaded), 512), dtype=np.float32)
                ok = [j for j, tensor in enumerate(loaded) if tensor is not None]
                if ok:
                    batch = torch.stack([loaded[j] for j in ok]).to(self.device)
                    feats = self.model.encode_image(batch).float()
                    out[ok] = (feats / feats.norm(dim=-1, keepdim=True)).cpu().numpy()
                chunks.append(out)
        return np.concatenate(chunks)


def show_embeddings(show: Show, cache_dir: Path, encoder: ClipEncoder | None = None) -> np.ndarray:
    """Embeddings aligned with ``show.frames``; re-encodes only when the frame list changed."""
    path = cache_dir / f"{show.key}.npz"
    if path.is_file():
        with np.load(path) as data:
            if data["frames"].tolist() == show.frames:
                return data["emb"]
    encoder = encoder or ClipEncoder()
    suffix = {p.stem: p for p in show.previews_dir.glob("*.[jJ][pP][gG]")}
    emb = encoder.encode([suffix[s] for s in show.frames])
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.savez(path, frames=np.array(show.frames), emb=emb)
    return emb


def encode_isolated(paths: list[Path]) -> np.ndarray:
    """Encode in a child process and return its memory afterwards.

    Celery forks its workers, and Metal can abort a forked process outright. An abort in the
    child surfaces here as CalledProcessError instead of killing the analyze job.
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "emb.npy"
        subprocess.run(
            [sys.executable, "-m", "taste.embed", str(out)],
            input=json.dumps([str(p) for p in paths]),
            text=True,
            check=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=120 + 0.2 * len(paths),
        )
        return np.load(out)


if __name__ == "__main__":
    np.save(sys.argv[1], ClipEncoder().encode([Path(p) for p in json.load(sys.stdin)]))
