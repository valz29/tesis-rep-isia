"""RETFound con ajuste parcial: se entrenan los ultimos N bloques del ViT-L y una cabeza nueva.

- Las imagenes se preprocesan UNA vez (preprocessing.preprocess_image) y se guardan en una cache uint8;
  los aumentos y la normalizacion se hacen en GPU. Asi cada epoca no repite recorte, CLAHE ni JPEG.
- Tasas de aprendizaje decrecientes por capa, como en el repo de RETFound (util/lr_decay.py).
- El mejor punto se elige por QWK en validacion. El conjunto de prueba NO se usa aqui.

    .\\.venv\\Scripts\\python.exe retfound_partial.py --run runs/retfound_partial8_mezcla_seed42
"""
from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

import preprocessing
from retfound_frozen import build_encoder, default_weights, sha256_file
from retinazo import LABELS, metrics, referable_metrics, save_json

SIZE = preprocessing.INPUT_SIZE
DEPTH = 24


class RawImages(Dataset):
    """Imagen preprocesada en uint8 HxWx3. Sin retina o ilegible: ok=False (se excluye, nunca se inventa)."""

    def __init__(self, paths: list[str]):
        self.paths = paths

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, index: int):
        try:
            with Image.open(self.paths[index]) as image:
                return torch.from_numpy(preprocessing.preprocess_image(image)), True
        except (preprocessing.InvalidFundusImage, OSError, ValueError):
            return torch.zeros(SIZE, SIZE, 3, dtype=torch.uint8), False


def cache_meta(frame: pd.DataFrame) -> dict:
    return {"size": SIZE, "clahe_clip": preprocessing.CLAHE_CLIP_LIMIT, "clahe_grid": list(preprocessing.CLAHE_TILE_GRID),
            "fundus_threshold": preprocessing.FUNDUS_THRESHOLD, "rows": len(frame),
            "paths_hash": pd.util.hash_pandas_object(frame.path, index=False).sum().item()}


def build_cache(frame: pd.DataFrame, prefix: Path, workers: int) -> tuple[Path, np.ndarray]:
    """Devuelve (ruta del .npy de imagenes, mascara ok). Reutiliza la cache solo si el preprocesamiento no cambio."""
    images, flags, meta_path = Path(f"{prefix}.u8.npy"), Path(f"{prefix}.ok.npy"), Path(f"{prefix}.meta.json")
    meta = cache_meta(frame)
    if flags.exists() and meta_path.exists():
        if json.loads(meta_path.read_text()) != meta:
            raise SystemExit(f"La cache {prefix} no coincide con el preprocesamiento o las particiones actuales. Borrala.")
        return images, np.load(flags)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    array = np.lib.format.open_memmap(images, mode="w+", dtype=np.uint8, shape=(len(frame), SIZE, SIZE, 3))
    ok = np.zeros(len(frame), dtype=bool)
    position = 0
    loader = DataLoader(RawImages(frame.path.tolist()), batch_size=64, num_workers=workers)
    for batch, good in tqdm(loader, desc=f"cache {prefix.name}", leave=False):
        array[position:position + len(good)] = batch.numpy()
        ok[position:position + len(good)] = good.numpy()
        position += len(good)
    array.flush()
    del array
    np.save(flags, ok)
    meta_path.write_text(json.dumps(meta))  # al final: una cache a medias nunca parece valida
    return images, ok


class CachedImages(Dataset):
    def __init__(self, path: Path, rows: np.ndarray, labels: np.ndarray):
        self.path, self.rows, self.labels, self.array = path, rows, labels, None

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index: int):
        if self.array is None:  # se abre dentro de cada worker
            self.array = np.load(self.path, mmap_mode="r")
        return torch.from_numpy(np.array(self.array[self.rows[index]])), int(self.labels[index])  # copia: el memmap es de solo lectura


def to_float(batch: torch.Tensor, device) -> torch.Tensor:
    """uint8 BxHxWx3 -> float 0..1 BxCxHxW en el dispositivo."""
    return batch.to(device, non_blocking=True).permute(0, 3, 1, 2).float() / 255.0


def normalize(x: torch.Tensor) -> torch.Tensor:
    mean = torch.tensor(preprocessing.NORM_MEAN, device=x.device).view(1, 3, 1, 1)
    std = torch.tensor(preprocessing.NORM_STD, device=x.device).view(1, 3, 1, 1)
    return (x - mean) / std


def augment(x: torch.Tensor) -> torch.Tensor:
    """Aumentos por imagen en GPU: giro, escala, desplazamiento, espejo, brillo, contraste y desenfoque.

    Intentan imitar la variacion de una captura con celular y lente 20D; no sustituyen validar con fotos reales.
    """
    b, _, height, width = x.shape
    device = x.device
    uniform = lambda low, high, *shape: low + (high - low) * torch.rand(*shape, device=device)
    angle, scale = uniform(-math.radians(15), math.radians(15), b), uniform(0.9, 1.1, b)
    flip = torch.where(torch.rand(b, device=device) < 0.5, -1.0, 1.0)
    shift = uniform(-0.05, 0.05, b, 2)
    cos, sin = torch.cos(angle) / scale, torch.sin(angle) / scale
    theta = torch.stack([torch.stack([cos * flip, -sin, shift[:, 0]], 1), torch.stack([sin * flip, cos, shift[:, 1]], 1)], 1)
    x = F.grid_sample(x, F.affine_grid(theta, list(x.shape), align_corners=False), mode="bilinear", padding_mode="zeros", align_corners=False)
    mean = x.mean(dim=(1, 2, 3), keepdim=True)
    x = ((x - mean) * uniform(0.8, 1.2, b, 1, 1, 1) + mean) * uniform(0.8, 1.2, b, 1, 1, 1)
    # Desenfoque gaussiano en el 30 % de las imagenes (sigma ~ 0 equivale a no desenfocar).
    sigma = torch.where(torch.rand(b, device=device) < 0.3, uniform(0.5, 2.0, b), torch.zeros(b, device=device)).clamp_min(1e-3)
    taps = torch.arange(7, device=device, dtype=torch.float32) - 3
    kernel = torch.exp(-(taps[None] ** 2) / (2 * sigma[:, None] ** 2))
    kernel = (kernel / kernel.sum(1, keepdim=True)).repeat_interleave(3, 0)
    y = F.conv2d(x.reshape(1, b * 3, height, width), kernel.view(b * 3, 1, 1, 7), padding=(0, 3), groups=b * 3)
    y = F.conv2d(y, kernel.view(b * 3, 1, 7, 1), padding=(3, 0), groups=b * 3)
    return y.reshape(b, 3, height, width).clamp(0, 1)


def set_mode(encoder: torch.nn.Module, frozen_blocks: int, training: bool) -> None:
    encoder.train(training)
    if training:  # la parte congelada nunca entra en modo entrenamiento (sin drop_path)
        encoder.patch_embed.eval()
        for block in encoder.blocks[:frozen_blocks]:
            block.eval()


def forward(encoder: torch.nn.Module, x: torch.Tensor, frozen_blocks: int) -> torch.Tensor:
    x = encoder.norm_pre(encoder.patch_drop(encoder._pos_embed(encoder.patch_embed(x))))
    with torch.no_grad():
        for block in encoder.blocks[:frozen_blocks]:
            x = block(x)
    for block in encoder.blocks[frozen_blocks:]:
        x = block(x)
    return encoder.forward_head(encoder.norm(x))


def unfreeze(encoder: torch.nn.Module, trainable_blocks: int) -> int:
    for parameter in encoder.parameters():
        parameter.requires_grad = False
    for block in encoder.blocks[DEPTH - trainable_blocks:]:
        for parameter in block.parameters():
            parameter.requires_grad = True
    for module in (encoder.fc_norm, encoder.head):
        for parameter in module.parameters():
            parameter.requires_grad = True
    return DEPTH - trainable_blocks


def param_groups(encoder: torch.nn.Module, decay: float, weight_decay: float) -> list[dict]:
    """Decaimiento de LR por capa como util/lr_decay.py de RETFound: cabeza y fc_norm x1, bloque 23 x decay, ..."""
    groups: dict = {}
    for name, parameter in encoder.named_parameters():
        if not parameter.requires_grad:
            continue
        layer = int(name.split(".")[1]) + 1 if name.startswith("blocks.") else DEPTH + 1
        plain = parameter.ndim == 1 or name.endswith(".bias")
        group = groups.setdefault((layer, plain), {"params": [], "scale": decay ** (DEPTH + 1 - layer), "weight_decay": 0.0 if plain else weight_decay})
        group["params"].append(parameter)
    return list(groups.values())


def learning_rate(step: int, total: int, warmup: int, base: float, minimum: float) -> float:
    if step < warmup:
        return base * step / warmup
    return minimum + (base - minimum) * 0.5 * (1 + math.cos(math.pi * (step - warmup) / max(1, total - warmup)))


@torch.no_grad()
def predict(encoder, loader, frozen_blocks: int, device) -> tuple[np.ndarray, np.ndarray]:
    set_mode(encoder, frozen_blocks, False)
    probabilities, labels = [], []
    for batch, y in tqdm(loader, leave=False):
        with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
            logits = forward(encoder, normalize(to_float(batch, device)), frozen_blocks)
        probabilities.append(logits.float().softmax(1).cpu().numpy())
        labels.append(y.numpy())
    return np.concatenate(probabilities), np.concatenate(labels)


def evaluate(probabilities: np.ndarray, labels: np.ndarray) -> dict:
    predictions = probabilities.argmax(1)
    result = metrics(labels.tolist(), predictions.tolist())
    result["referable"] = referable_metrics(labels, predictions, probabilities)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--splits", type=Path, default=Path("splits/mezcla_seed42"))
    parser.add_argument("--run", type=Path, default=Path("runs/retfound_partial8_mezcla_seed42"))
    parser.add_argument("--cache", type=Path, default=Path("data/cache_mezcla_224"))
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--trainable-blocks", type=int, default=8)
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--patience", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--blr", type=float, default=0.005, help="LR base; lr = blr * batch/256 (RETFound).")
    parser.add_argument("--layer-decay", type=float, default=0.65)
    parser.add_argument("--weight-decay", type=float, default=0.05)
    parser.add_argument("--drop-path", type=float, default=0.1)
    parser.add_argument("--smoothing", type=float, default=0.1)
    parser.add_argument("--class-weights", choices=["none", "sqrt", "full"], default="none")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int, default=0, help="Prueba tecnica: N imagenes por particion, repartidas entre las 5 clases.")
    args = parser.parse_args()
    if args.run.exists():
        raise SystemExit("La carpeta de corrida ya existe. Usa --run con un nombre nuevo.")
    if not torch.cuda.is_available():
        raise SystemExit("CUDA no disponible. Ejecuta retinazo.py check.")
    if not 1 <= args.trainable_blocks <= DEPTH:
        raise SystemExit("--trainable-blocks debe estar entre 1 y 24.")
    device = torch.device("cuda")
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.cuda.manual_seed_all(args.seed)

    weights = args.weights or default_weights()
    args.run.mkdir(parents=True)
    import timm
    save_json(args.run / "config.json", {
        **{k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
        "weights": str(weights), "weights_sha256": sha256_file(weights), "torch": torch.__version__, "timm": timm.__version__,
        "preprocessing": cache_meta(pd.DataFrame({"path": []})) | {"mean": preprocessing.NORM_MEAN, "std": preprocessing.NORM_STD},
        "adaptation": f"partial fine-tuning, last {args.trainable_blocks} blocks", "test_partition_used": False, "smoke": bool(args.limit),
    })

    frames, loaders = {}, {}
    for name in ("train", "val"):
        source = args.splits / f"{name}.csv"
        (args.run / source.name).write_bytes(source.read_bytes())
        frame = pd.read_csv(source)
        if args.limit:
            frame = frame.groupby("diagnosis", group_keys=False).head(max(1, args.limit // len(LABELS))).reset_index(drop=True)
        prefix = (args.run / "cache" if args.limit else args.cache) / f"{name}_{preprocessing.INPUT_SIZE}"
        images, ok = build_cache(frame, prefix, args.workers)
        frame[~ok].to_csv(args.run / f"{name}_imagenes_excluidas.csv", index=False)
        print(f"{name}: {int(ok.sum())} imagenes, {int((~ok).sum())} excluidas", flush=True)
        frame = frame[ok].reset_index(drop=True)
        frame.to_csv(args.run / f"{name}_usadas.csv", index=False)
        dataset = CachedImages(images, np.flatnonzero(ok), frame.diagnosis.to_numpy())
        frames[name] = frame
        generator = torch.Generator().manual_seed(args.seed)
        loaders[name] = DataLoader(dataset, batch_size=args.batch_size, shuffle=name == "train", drop_last=name == "train", generator=generator,
                                   num_workers=min(args.workers, 4), persistent_workers=True, pin_memory=True)
    if set(frames["train"].diagnosis) != set(LABELS):
        raise SystemExit("Faltan clases en entrenamiento (usa --limit mayor).")

    encoder = build_encoder(weights, num_classes=len(LABELS), drop_path=args.drop_path, freeze=False).to(device)
    frozen = unfreeze(encoder, args.trainable_blocks)
    trainable = sum(p.numel() for p in encoder.parameters() if p.requires_grad)
    print(f"parametros entrenables: {trainable / 1e6:.1f} M de {sum(p.numel() for p in encoder.parameters()) / 1e6:.1f} M", flush=True)

    counts = np.bincount(frames["train"].diagnosis.to_numpy(), minlength=len(LABELS))
    weight = {"none": None, "sqrt": np.sqrt(counts.sum() / (len(LABELS) * counts)), "full": counts.sum() / (len(LABELS) * counts)}[args.class_weights]
    criterion = torch.nn.CrossEntropyLoss(weight=None if weight is None else torch.tensor(weight, dtype=torch.float32, device=device), label_smoothing=args.smoothing)
    groups = param_groups(encoder, args.layer_decay, args.weight_decay)
    optimizer = torch.optim.AdamW(groups, lr=0.0, betas=(0.9, 0.999))
    base_lr = args.blr * args.batch_size / 256
    steps_per_epoch = len(loaders["train"])
    total, warmup = args.epochs * steps_per_epoch, args.warmup * steps_per_epoch

    best, stale, history, step = -float("inf"), 0, [], 0
    for epoch in range(args.epochs):
        set_mode(encoder, frozen, True)
        started, running, seen = time.time(), 0.0, 0
        torch.cuda.reset_peak_memory_stats()
        for batch, y in tqdm(loaders["train"], desc=f"epoca {epoch + 1}", leave=False):
            for group in optimizer.param_groups:
                group["lr"] = learning_rate(step, total, warmup, base_lr, 1e-6) * group["scale"]
            x, y = augment(to_float(batch, device)), y.to(device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                loss = criterion(forward(encoder, normalize(x), frozen).float(), y)
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            running, seen, step = running + loss.item() * len(y), seen + len(y), step + 1
        probabilities, labels = predict(encoder, loaders["val"], frozen, device)
        result = evaluate(probabilities, labels)
        score = result["qwk"] if result["qwk"] is not None else -1.0
        row = {"epoch": epoch + 1, "train_loss": running / seen, "val_qwk": score, "val_accuracy": result["accuracy"], "val_macro_f1": result["macro_f1"],
               "val_referable": result["referable"], "seconds": round(time.time() - started), "peak_gb": round(torch.cuda.max_memory_allocated() / 1024**3, 2)}
        history.append(row)
        save_json(args.run / "history.json", history)
        print(json.dumps({k: row[k] for k in ("epoch", "train_loss", "val_qwk", "val_accuracy", "seconds", "peak_gb")}), flush=True)
        if score > best:
            best, stale = score, 0
            torch.save({"state_dict": encoder.state_dict(), "epoch": epoch + 1, "val_qwk": score, "trainable_blocks": args.trainable_blocks}, args.run / "best.pt")
            frames["val"].assign(**{f"p{d}": probabilities[:, d] for d in LABELS}, prediction=probabilities.argmax(1)).to_csv(args.run / "val_predictions.csv", index=False)
            save_json(args.run / "val_metrics.json", result | {"epoch": epoch + 1})
        else:
            stale += 1
            if stale >= args.patience and epoch + 1 > args.warmup:
                print("Parada temprana.")
                break
    final = json.loads((args.run / "val_metrics.json").read_text())
    print(json.dumps({k: final[k] for k in ("epoch", "accuracy", "macro_f1", "qwk", "referable")}, indent=2))


if __name__ == "__main__":
    main()
