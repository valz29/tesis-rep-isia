"""RETFound congelado: calcula las caracteristicas una sola vez y entrena solo una cabeza lineal.

Usa el mismo preprocesamiento que la inferencia (preprocessing.py). El conjunto de prueba NO se
procesa aqui: se abrira una sola vez, al cerrar la comparacion. Los pesos se leen del cache de
Hugging Face (YukunZhou/RETFound_mae_natureCFP) y su SHA-256 queda guardado con la corrida.

    .\\.venv\\Scripts\\python.exe retfound_frozen.py --run runs/retfound_frozen_mezcla_seed42
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from PIL import Image
from torch.utils.data import DataLoader
from tqdm import tqdm

import preprocessing
from retinazo import LABELS, metrics, referable_metrics, save_json

FEATURE_DIM = 1024
# Combinaciones de la cabeza; se elige SOLO con la validacion.
HEAD_GRID = [{"lr": lr, "weighted": weighted} for lr in (3e-4, 1e-3, 3e-3) for weighted in (True, False)]


def default_weights() -> Path:
    found = sorted((Path.home() / ".cache/huggingface/hub/models--YukunZhou--RETFound_mae_natureCFP/snapshots").glob("*/RETFound_mae_natureCFP.pth"))
    if not found:
        raise FileNotFoundError("No se encontro RETFound_mae_natureCFP.pth en el cache de Hugging Face. Usa --weights.")
    return found[0]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 24):
            digest.update(chunk)
    return digest.hexdigest()


class FundusImages:
    """Devuelve (tensor, ok). Una imagen sin retina o ilegible da ok=False y se excluye, nunca se inventa."""

    def __init__(self, paths: list[str]):
        self.paths = paths

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, index: int):
        try:
            with Image.open(self.paths[index]) as image:
                return torch.from_numpy(preprocessing.preprocess(image)), True
        except (preprocessing.InvalidFundusImage, OSError, ValueError):
            size = preprocessing.INPUT_SIZE
            return torch.zeros(3, size, size), False


def build_encoder(weights: Path, num_classes: int = 0, drop_path: float = 0.0, freeze: bool = True) -> torch.nn.Module:
    from timm.models.vision_transformer import VisionTransformer
    encoder = VisionTransformer(img_size=preprocessing.INPUT_SIZE, patch_size=16, embed_dim=FEATURE_DIM, depth=24, num_heads=16,
                                mlp_ratio=4, qkv_bias=True, norm_layer=partial(torch.nn.LayerNorm, eps=1e-6), num_classes=num_classes,
                                global_pool="avg", drop_path_rate=drop_path)
    # weights_only=False solo porque son los pesos oficiales de RETFound (traen argparse.Namespace). No usar con archivos ajenos.
    checkpoint = torch.load(weights, map_location="cpu", weights_only=False)
    state = checkpoint.get("model", checkpoint)
    state = {key: value for key, value in state.items() if not key.startswith(("decoder", "mask_token"))}
    result = encoder.load_state_dict(state, strict=False)
    # Con pooling promedio RETFound reemplaza 'norm' por 'fc_norm' (sin pesos preentrenados).
    # fc_norm y la cabeza (si num_classes > 0) se inicializan de cero.
    missing = set(result.missing_keys) - {"fc_norm.weight", "fc_norm.bias", "head.weight", "head.bias"}
    unexpected = {key for key in result.unexpected_keys if not key.startswith("norm.")}
    if missing or unexpected:
        raise ValueError(f"Los pesos no coinciden con ViT-L/16. Faltan: {sorted(missing)[:5]} Sobran: {sorted(unexpected)[:5]}")
    if freeze:
        for parameter in encoder.parameters():
            parameter.requires_grad = False
    return encoder.eval()


def extract(encoder, frame: pd.DataFrame, args, device) -> tuple[np.ndarray, np.ndarray]:
    loader = DataLoader(FundusImages(frame.path.tolist()), batch_size=args.batch_size, num_workers=args.workers, persistent_workers=args.workers > 0)
    features, flags = [], []
    with torch.inference_mode(), torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
        for batch, ok in tqdm(loader, leave=False):
            features.append(encoder(batch.to(device)).float().cpu().numpy())
            flags.append(ok.numpy())
    return np.concatenate(features), np.concatenate(flags)


def train_head(xt, yt, xv, yv, lr: float, weighted: bool, epochs: int, seed: int, device, patience: int = 15):
    """Cabeza lineal con BatchNorm sin parametros (como el 'linear probing' de MAE). Elige la epoca por QWK de validacion."""
    torch.manual_seed(seed)
    head = torch.nn.Sequential(torch.nn.BatchNorm1d(xt.shape[1], affine=False), torch.nn.Linear(xt.shape[1], len(LABELS))).to(device)
    counts = np.bincount(yt.cpu().numpy(), minlength=len(LABELS))
    weight = torch.tensor(len(yt) / (len(LABELS) * np.maximum(counts, 1)), dtype=torch.float32, device=device) if weighted else None
    criterion = torch.nn.CrossEntropyLoss(weight=weight)
    optimizer = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=1e-4)
    batch = 1024
    steps = epochs * ((len(yt) + batch - 1) // batch)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=steps)
    generator = torch.Generator(device=device).manual_seed(seed)
    best, best_state, stale, history = -float("inf"), None, 0, []
    for epoch in range(epochs):
        head.train()
        order = torch.randperm(len(yt), device=device, generator=generator)
        for start in range(0, len(yt), batch):
            index = order[start:start + batch]
            optimizer.zero_grad(set_to_none=True)
            criterion(head(xt[index]), yt[index]).backward()
            optimizer.step()
            scheduler.step()
        head.eval()
        with torch.no_grad():
            logits = head(xv)
        result = metrics(yv.cpu().tolist(), logits.argmax(1).cpu().tolist())
        score = result["qwk"] if result["qwk"] is not None else -1.0
        history.append({"epoch": epoch + 1, "val_qwk": score, "val_accuracy": result["accuracy"]})
        if score > best:
            best, best_state, stale = score, copy.deepcopy(head.state_dict()), 0
        else:
            stale += 1
            if stale >= patience:
                break
    head.load_state_dict(best_state)
    return head.eval(), best, history


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--splits", type=Path, default=Path("splits/mezcla_seed42"))
    parser.add_argument("--run", type=Path, default=Path("runs/retfound_frozen_mezcla_seed42"))
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--limit", type=int, default=0, help="Prueba tecnica: N imagenes por particion, repartidas entre las 5 clases.")
    parser.add_argument("--allow-cpu", action="store_true")
    args = parser.parse_args()
    if args.run.exists():
        raise SystemExit("La carpeta de corrida ya existe. Usa --run con un nombre nuevo.")
    if not torch.cuda.is_available() and not args.allow_cpu:
        raise SystemExit("CUDA no disponible. Ejecuta retinazo.py check.")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    weights = args.weights or default_weights()
    args.run.mkdir(parents=True)
    import timm
    save_json(args.run / "config.json", {
        **{k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
        "weights": str(weights), "weights_sha256": sha256_file(weights), "torch": torch.__version__, "timm": timm.__version__,
        "preprocessing": {"size": preprocessing.INPUT_SIZE, "mean": preprocessing.NORM_MEAN, "std": preprocessing.NORM_STD,
                          "clahe_clip": preprocessing.CLAHE_CLIP_LIMIT, "clahe_grid": preprocessing.CLAHE_TILE_GRID},
        "adaptation": "frozen encoder + linear head", "test_partition_used": False, "smoke": bool(args.limit),
    })
    encoder = build_encoder(weights).to(device)

    data = {}
    for name in ("train", "val"):
        source = args.splits / f"{name}.csv"
        (args.run / source.name).write_bytes(source.read_bytes())
        frame = pd.read_csv(source)
        if args.limit:
            frame = frame.groupby("diagnosis", group_keys=False).head(max(1, args.limit // len(LABELS))).reset_index(drop=True)
        features, ok = extract(encoder, frame, args, device)
        frame[~ok].to_csv(args.run / f"{name}_imagenes_excluidas.csv", index=False)
        print(f"{name}: {int(ok.sum())} imagenes, {int((~ok).sum())} excluidas", flush=True)
        frame, features = frame[ok].reset_index(drop=True), features[ok]
        np.save(args.run / f"features_{name}.npy", features)
        frame.to_csv(args.run / f"{name}_usadas.csv", index=False)
        data[name] = (frame, torch.from_numpy(features).to(device), torch.tensor(frame.diagnosis.to_numpy(), device=device))
    del encoder
    torch.cuda.empty_cache()

    (train_frame, xt, yt), (val_frame, xv, yv) = data["train"], data["val"]
    if set(train_frame.diagnosis) != set(LABELS):
        raise SystemExit("Faltan clases en entrenamiento (usa --limit mayor).")
    search, best = [], None
    for combo in HEAD_GRID:
        head, score, history = train_head(xt, yt, xv, yv, combo["lr"], combo["weighted"], args.epochs, args.seed, device)
        search.append({**combo, "best_val_qwk": score, "epochs_run": len(history)})
        print(combo, "val QWK", round(score, 4), flush=True)
        if best is None or score > best[1]:
            best = (head, score, combo, history)
    head, score, combo, history = best
    save_json(args.run / "head_search.json", search)
    save_json(args.run / "history.json", history)
    torch.save({"state_dict": head.state_dict(), "combo": combo, "val_qwk": score, "weights_sha256": json.loads((args.run / "config.json").read_text())["weights_sha256"]}, args.run / "best_head.pt")
    with torch.no_grad():
        probabilities = head(xv).softmax(1).cpu().numpy()
    predictions = probabilities.argmax(1)
    result = metrics(val_frame.diagnosis.tolist(), predictions.tolist())
    result["referable"] = referable_metrics(val_frame.diagnosis.to_numpy(), predictions, probabilities)
    result["head"] = combo
    save_json(args.run / "val_metrics.json", result)
    for degree in LABELS:
        val_frame[f"p{degree}"] = probabilities[:, degree]
    val_frame["prediction"] = predictions
    val_frame.to_csv(args.run / "val_predictions.csv", index=False)
    print(json.dumps({k: result[k] for k in ("accuracy", "macro_f1", "qwk", "referable", "head")}, indent=2))


if __name__ == "__main__":
    main()
