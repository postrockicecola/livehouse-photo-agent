from __future__ import annotations

import json

from scripts.eval.build_defects_db import build_defects_db


def test_build_defects_db_supports_nested_and_flat_label_fields(tmp_path) -> None:
    labels_path = tmp_path / "labels.jsonl"
    labels_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "file": "low.jpg",
                        "overall": 32,
                        "dims": {"focus_sharpness": 2},
                    }
                ),
                json.dumps(
                    {
                        "file": "exposure.png",
                        "overall_score": 70,
                        "exposure_control": 1,
                    }
                ),
                json.dumps({"file": "good.webp", "overall": 90, "dims": {}}),
            ]
        ),
        encoding="utf-8",
    )

    defects = build_defects_db(labels_path)

    assert defects["low.jpg"]["reasons"] == [
        "low_overall_score",
        "out_of_focus",
    ]
    assert defects["exposure.png"]["reasons"] == ["poor_exposure"]
    assert "good.webp" not in defects
