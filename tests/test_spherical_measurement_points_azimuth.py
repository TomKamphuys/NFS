import numpy as np

from nfs.plugins.spherical_measurement_points import SphericalMeasurementPoints
from nfs.plugins.spherical_measurement_points_arcs import SphericalMeasurementPointsArcs
from nfs.plugins.spherical_measurement_points_arcs_random import SphericalMeasurementPointsArcsRandom
from nfs.plugins.spherical_measurement_points_sorted import SphericalMeasurementPointsSorted


def test_spherical_measurement_points_positive_x_azimuth():
    points = SphericalMeasurementPoints(nr_of_points=100, wall_spacing=1.0, radius=100.0)

    assert np.isclose(points.next().t(), 0.0)


def _expected_ring_angles(phis, decimals):
    angles = np.rad2deg(phis)
    angles = np.where(angles > 180.0, angles - 360.0, angles)
    return np.sort(np.around(angles, decimals))


def _assert_ring_angles(points, theta, angle_decimals, coordinate_decimals=None):
    target_radius = points._radius * np.sin(theta)
    target_z = points._radius * np.cos(theta)
    if coordinate_decimals is not None:
        target_radius = np.around(target_radius, coordinate_decimals)
        target_z = np.around(target_z, coordinate_decimals)

    ring = np.isclose(points._r_cyl, target_radius) & np.isclose(points._z_cyl, target_z)
    actual_angles = np.sort(points._theta_cyl[ring])
    phis = points._phis[np.isclose(points._thetas, theta)]

    assert np.allclose(actual_angles, _expected_ring_angles(phis, angle_decimals))


def test_spherical_measurement_points_sorted_azimuths():
    points = SphericalMeasurementPointsSorted(
        nr_of_points=100,
        wall_spacing=10.0,
        radius=100.0,
        speaker_height=0.0,
        speaker_width=0.0,
        speaker_depth=0.0,
    )

    _assert_ring_angles(points, points._thetas[0], angle_decimals=2, coordinate_decimals=2)


def test_spherical_measurement_points_arcs_azimuths():
    points = SphericalMeasurementPointsArcs(nr_of_points=100, wall_spacing=10.0, radius=100.0)
    theta = next(theta for theta in points._thetas if points._radius * np.sin(theta) > 30.0)

    _assert_ring_angles(points, theta, angle_decimals=0)


def test_spherical_measurement_points_arcs_random_azimuths():
    points = SphericalMeasurementPointsArcsRandom(
        nr_of_points=100,
        wall_spacing=10.0,
        radius=100.0,
        homing_gap=10.0,
        pole_gap=30.0,
    )
    radius, angles, heights = points._convert_to_sorted_cylindrical_coordinates(
        np.array([1.0, 0.0]),
        np.array([0.0, 1.0]),
        np.array([10.0, -10.0]),
    )

    assert np.allclose(radius, [1.0, 1.0])
    assert np.allclose(angles, [0.0, 90.0])
    assert np.array_equal(heights, [10.0, -10.0])
