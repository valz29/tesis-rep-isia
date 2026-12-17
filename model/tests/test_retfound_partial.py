import itertools

import numpy as np
import torch

import preprocessing
from retfound_partial import augment, learning_rate, normalize, to_float


def test_gpu_normalization_matches_the_inference_preprocessing():
    rng = np.random.default_rng(0)
    rgb = rng.integers(0, 256, size=(224, 224, 3), dtype=np.uint8)
    got = normalize(to_float(torch.from_numpy(rgb)[None], torch.device("cpu")))[0].numpy()
    assert np.abs(got - preprocessing.normalize(rgb)).max() < 1e-5


def test_augmentation_keeps_shape_range_and_the_black_background():
    torch.manual_seed(0)
    x = torch.rand(8, 3, 64, 64)
    x[:, :, :4, :] = 0
    y = augment(x)
    assert y.shape == x.shape and y.min() >= 0 and y.max() <= 1
    assert not torch.equal(y, x)
    assert augment(torch.zeros(4, 3, 64, 64)).abs().max() == 0  # el fondo negro sigue negro


def test_learning_rate_warms_up_then_decays_to_the_minimum():
    values = [learning_rate(s, 100, 10, 1e-3, 1e-6) for s in range(101)]
    assert values[0] == 0 and abs(values[10] - 1e-3) < 1e-9
    assert all(a >= b for a, b in itertools.pairwise(values[10:]))
    assert abs(values[100] - 1e-6) < 1e-9
