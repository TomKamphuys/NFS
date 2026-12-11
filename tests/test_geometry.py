from nfs.datatypes import CylindricalPosition
from nfs.utils.geometry import cart_to_cyl, cyl_to_cart
import numpy as np

def test_cylindrical_position_equality():
    position1 = CylindricalPosition(1.0, 2.0, 3.0)
    position2 = CylindricalPosition(1.0, 2.0, 3.0)
    position3 = CylindricalPosition(4.0, 5.0, 6.0)
    assert position1 == position2
    assert position1 != position3


def test_cylindrical_position_subtraction():
    pos1 = CylindricalPosition(10.0, 180.0, 5.0)
    pos2 = CylindricalPosition(2.0, 30.0, 1.0)
    result = pos1 - pos2
    assert result.r() == 8.0
    assert result.t() == 150.0
    assert result.z() == 4.0


def test_cylindrical_position_length():
    position = CylindricalPosition(3.0, 0.0, 4.0)
    assert position.length() == 5.0

def test_cyl_to_cart():
    position = CylindricalPosition(100.0, 90.0, 10.0)
    x, y, z = cyl_to_cart(position)
    assert np.isclose(x, 0.0)
    assert np.isclose(y, 100.0)
    assert np.isclose(z, 10.0)


def test_cart_to_cyl_axis_convention_and_round_trip():
    positive_x = cart_to_cyl(2.0, 0.0, 3.0)
    positive_y = cart_to_cyl(0.0, 2.0, 3.0)

    assert np.allclose(positive_x, (2.0, 0.0, 3.0))
    assert np.allclose(positive_y, (2.0, 90.0, 3.0))

    x, y, z = cyl_to_cart(CylindricalPosition(*positive_y))
    assert np.allclose((x, y, z), (0.0, 2.0, 3.0))


def test_cart_to_cyl_accepts_numpy_arrays():
    x = np.array([1.0, 0.0, -1.0, 0.0])
    y = np.array([0.0, 1.0, 0.0, -1.0])
    z = np.array([2.0, 3.0, 4.0, 5.0])

    radius, angle, height = cart_to_cyl(x, y, z)

    assert np.allclose(radius, np.ones(4))
    assert np.allclose(angle, (0.0, 90.0, 180.0, -90.0))
    assert np.allclose(height, z)
