import pytest

from nfs.datatypes import CylindricalPosition
from nfs.measurement_review import coordinates
from nfs.naming import DimitriNamingConvention
from nfs.utils.dsp import DSPUtils


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "NA"),
        (4.5, "4p5"),
        (-37.5, "-37p5"),
        (0.0, "0p0"),
        (1e-5, "0p0"),
        (-1.25e-7, "-0p0"),
    ],
)
def test_fmt_num_for_name(value, expected):
    assert DSPUtils.fmt_num_for_name(value) == expected


def test_fmt_num_for_name_uses_one_decimal_place():
    value = 1.0000000003174137e-05

    formatted = DSPUtils.fmt_num_for_name(value)

    assert formatted == "0p0"
    assert "e" not in formatted.lower()


@pytest.mark.parametrize("prefix", [None, "Session_2026"])
def test_dimitri_paths_with_small_coordinates_parse(prefix, tmp_path):
    position = CylindricalPosition(250.0, -37.5, 1.0000000003174137e-05)
    naming = DimitriNamingConvention()
    paths = (
        naming.build_ir_path(position, tmp_path, prefix),
        naming.build_dist_path(position, tmp_path, prefix),
    )

    for path in paths:
        assert "e-" not in path.name.lower()
        _, parsed = coordinates(path.name)
        assert parsed == (250.0, -37.5, 0.0)
