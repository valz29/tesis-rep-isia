import numpy as np
import torch
from PIL import Image

import preprocessing
from retfound_frozen import FundusImages, train_head


def test_unreadable_or_retina_less_images_are_flagged_not_invented(tmp_path):
    black = tmp_path / "black.jpg"
    Image.new("RGB", (200, 200)).save(black)
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not an image")
    tensor, ok = FundusImages([str(black), str(broken)])[0]
    assert not ok and tensor.shape == (3, preprocessing.INPUT_SIZE, preprocessing.INPUT_SIZE)
    assert not FundusImages([str(black), str(broken)])[1][1]


def test_head_learns_separable_features_and_is_reproducible():
    rng = np.random.default_rng(0)
    labels = np.repeat(np.arange(5), 60)
    features = rng.normal(size=(300, 16)).astype(np.float32)
    features[np.arange(300), labels] += 6.0
    x, y = torch.from_numpy(features), torch.from_numpy(labels)
    # 300 muestras = 1 paso por epoca; hacen falta muchas epocas para llegar a convergencia.
    first, qwk, _ = train_head(x, y, x, y, lr=3e-2, weighted=True, epochs=200, seed=1, device=torch.device("cpu"))
    again, _, _ = train_head(x, y, x, y, lr=3e-2, weighted=True, epochs=200, seed=1, device=torch.device("cpu"))
    assert qwk > 0.95
    assert torch.equal(first(x), again(x))
