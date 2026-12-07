import numpy as np

from analyze_monitor_intensity_noise import mean_variance, plateau_variance, reference_mean_candidates, variogram_parts


def test_lag_and_drift_components():
    rng = np.random.default_rng(42)
    noise = rng.normal(size=(10, 12))
    samples = np.arange(10)[:, None] + noise
    stats, _ = variogram_parts(samples, np.repeat(np.arange(3),4))
    np.testing.assert_allclose(stats[:, 1], stats[:, 2:].sum(axis=1))
    for lag in (1, 3, 6, 9):
        np.testing.assert_allclose(stats[lag-1, 1]/stats[lag-1, 0],
                                   .5*np.mean((samples[lag:]-samples[:-lag])**2))


def test_plateau_and_mean_uncertainty():
    assert plateau_variance(np.arange(1,10)) is None
    assert plateau_variance(np.zeros(9)) is None
    assert plateau_variance([4.]*9) == 4.
    assert mean_variance(None, [1.]*9, 10) is None
    assert np.isclose(mean_variance(4., [4.]*9, 10), .4)
    assert np.isclose(mean_variance(4., [3.]*9, 10), 1.3)
    estimates = reference_mean_candidates(4., [3.]*9)
    assert np.isclose(estimates["candidateSaved3FrameMeanVarianceCode2"], 2.)
    assert np.isclose(estimates["candidateReferenceMeanVarianceCode2"], 1.3)
    assert all(v is None for v in reference_mean_candidates(None, [1.]*9).values())
