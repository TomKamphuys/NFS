from nfs.plugins.spherical_measurement_points import SphericalMeasurementPoints


def test_spherical_measurement_points_ready_after_all_points():
    points = SphericalMeasurementPoints(nr_of_points=100, wall_spacing=1.0, radius=100.0)
    total_points = points.total_points()
    yielded_points = 0

    assert not points.ready()
    while not points.ready():
        assert yielded_points < total_points
        points.next()
        yielded_points += 1

    assert yielded_points == total_points
