"""Record accepted SciPy iterations without treating finite differences as passes."""
from inspect import signature

import numpy as np
from scipy.optimize import least_squares

SUPPORTS_CALLBACK = "callback" in signature(least_squares).parameters


def capture_iterations(states):
    return {"callback": lambda x: states.append(x.copy())} if SUPPORTS_CALLBACK else {}


def projection_snapshot(label, frames, world, pixels, observations, training=None, withheld=None):
    finite = np.isfinite(world).all(axis=1) & np.isfinite(pixels).all(axis=1)
    if not finite.any():
        return None
    frames = frames[finite]
    world = world[finite]
    pixels = pixels[finite]
    errors = pixels - observations[finite]
    return {
        "label": label, "kind": "iteration",
        "path": [[int(f), *np.round(p, 3)] for f,p in zip(frames,pixels)],
        "world": [[int(f), *np.round(p, 5)] for f,p in zip(frames,world)],
        "rmsPx": float(np.sqrt(np.mean(np.sum(errors**2,axis=1)))),
        **({"trainingFrames": [int(f) for f in training]} if training is not None else {}),
        **({"withheldFrames": [int(f) for f in withheld]} if withheld is not None else {}),
    }
