"""Patient-level splits for the unified APTOS + EyePACS download (MEZCLA / dr_unified_v2).

The folders shipped with the download (train/val/test) are ignored: 33 % of its EyePACS
patients have eyes in more than one of them. Only the class folder is used, as the label.

Writes train.csv / val.csv / test.csv with the columns retinazo.py already reads
(path, diagnosis) plus source, patient_id and sha256_file.

    py retinazo-venv python prepare_mezcla.py --data data/mezcla --splits splits/mezcla_seed42
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold

LABELS = [0, 1, 2, 3, 4]
EYEPACS = re.compile(r"^(\d+)_(left|right)$")
APTOS = re.compile(r"^[0-9a-f]{12}$")
FOLDS = 20  # 14 train / 3 val / 3 test = 70 / 15 / 15


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def scan(root: Path) -> pd.DataFrame:
    rows = []
    for path in sorted(root.glob("*/[0-4]/*.jpg")):
        stem = path.stem
        label = int(path.parent.name)
        if EYEPACS.match(stem):
            source, patient = "eyepacs", "ep" + EYEPACS.match(stem).group(1)
        elif APTOS.match(stem):
            # APTOS has no patient id: every image is its own group (documented limitation).
            source, patient = "aptos", "ap" + stem
        else:
            source, patient = "variant", ""
        rows.append({"path": str(path), "stem": stem, "diagnosis": label, "source": source, "patient_id": patient})
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data/mezcla"))
    parser.add_argument("--splits", type=Path, default=Path("splits/mezcla_seed42"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.splits.exists():
        raise SystemExit("La carpeta de particiones ya existe. Conserva las particiones o usa otra ruta.")

    data = scan(args.data.resolve())
    print("imagenes encontradas:", len(data), data.source.value_counts().to_dict())

    # Filtered / augmented copies (GF-, -GF, ...) are derived from other images: never used.
    variants = data[data.source == "variant"]
    data = data[data.source != "variant"].reset_index(drop=True)

    with ThreadPoolExecutor(args.workers) as pool:
        data["sha256_file"] = list(pool.map(sha256_file, data.path, chunksize=64))

    # Identical files with different labels are excluded entirely; the label is never guessed.
    conflicting = data.groupby("sha256_file").diagnosis.transform("nunique") > 1
    conflicts = data[conflicting]
    data = data[~conflicting]
    duplicates = data[data.duplicated("sha256_file", keep="first")]
    data = data.drop_duplicates("sha256_file").reset_index(drop=True)

    folds = StratifiedGroupKFold(n_splits=FOLDS, shuffle=True, random_state=args.seed)
    data["fold"] = -1
    for fold, (_, index) in enumerate(folds.split(data, data.diagnosis, data.patient_id)):
        data.loc[index, "fold"] = fold
    names = {**{f: "train" for f in range(14)}, **{f: "val" for f in range(14, 17)}, **{f: "test" for f in range(17, 20)}}
    data["split"] = data.fold.map(names)

    patients = {name: set(frame.patient_id) for name, frame in data.groupby("split")}
    for first, second in [("train", "val"), ("train", "test"), ("val", "test")]:
        overlap = patients[first] & patients[second]
        if overlap:
            raise SystemExit(f"Fuga de pacientes entre {first} y {second}: {len(overlap)}")

    args.splits.mkdir(parents=True)
    variants.to_csv(args.splits / "variantes_excluidas.csv", index=False)
    conflicts.to_csv(args.splits / "conflictos_etiqueta_excluidos.csv", index=False)
    duplicates.to_csv(args.splits / "duplicados_exactos_retirados.csv", index=False)
    columns = ["path", "diagnosis", "source", "patient_id", "sha256_file"]
    summary = {}
    for name in ("train", "val", "test"):
        frame = data[data.split == name][columns]
        frame.to_csv(args.splits / f"{name}.csv", index=False)
        summary[name] = {"images": len(frame), "patients": int(frame.patient_id.nunique()),
                         "by_grade": {str(k): int(v) for k, v in frame.diagnosis.value_counts().sort_index().items()},
                         "by_source": frame.source.value_counts().to_dict()}
        print(name, summary[name])
    (args.splits / "protocolo.json").write_text(json.dumps({
        "seed": args.seed, "proportions": [0.70, 0.15, 0.15], "unit": "patient (EyePACS) / image (APTOS)",
        "download_splits_ignored": True, "variants_excluded": len(variants),
        "label_conflict_images_excluded": len(conflicts), "exact_duplicates_removed": len(duplicates),
        "splits": summary,
        "warning": "APTOS sin ID de paciente (split por imagen). Sin Messidor. Sin imagenes con lente 20D. "
                   "Duplicados aproximados no detectados. Etiquetas de EyePACS 2015 con ruido conocido.",
    }, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
