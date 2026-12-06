#!/usr/bin/env python3
"""
Balanced angular-coverage measurement grid constructor.

"""

import numpy as np
import pandas as pd
from loguru import logger

def calculate_geometry_from_cylindrical_waypoints(top_crit_pos, bot_crit_pos):
    """
    Calculates cylinder grid generation parameters from two physical critical points
    provided as tuples of cylindrical coordinates (r_xy_mm, phi_deg, z_mm).

    Parameters:
    top_crit_pos : tuple
        Coordinates of the critical top point (r, phi, z). Defines internal cylinder radius and top Z bound.
    bot_crit_pos : tuple
        Coordinates of the critical bottom point (r, phi, z). Defines bottom cutoff radius and bottom Z bound.

    Returns:
    dict
        Dictionary containing the computed parameters:
        - 'cyl_radius_mm': Internal radius in millimeters.
        - 'cyl_height_mm': Internal height in millimeters.
        - 'bottom_cutoff_mm': Bottom cutoff radius in millimeters.
        - 'z_offset_mm': The absolute Z center point calculated from the waypoints.
    """
    top_r_mm, _, top_z_mm = top_crit_pos
    bot_r_mm, _, bot_z_mm = bot_crit_pos

    return {
        'cyl_radius_mm': top_r_mm,
        'cyl_height_mm': abs(top_z_mm - bot_z_mm),
        'bottom_cutoff_mm': bot_r_mm,
        'z_offset_mm': (top_z_mm + bot_z_mm) / 2.0
    }

def generate_balanced_cylinder(radius_mm, height_mm, num_points, thickness_mm=50.0,
                               bottom_cutoff_mm=0.0, cap_fraction=None,
                               phi_min_deg=-180.0, phi_max_deg=180.0,
                               azimuth_density_ratio=1.0,
                               azimuth_weight_center_deg=0.0,
                               z_offset_mm=0.0, seed=42):
    """Sample the shell with angular density proportional to inner/outer ray distance.

    Distances are millimetres; output is quantized robot cylindrical coordinates.
    Cap allocation is nominal before exclusions, not a fixed final point count.
    """
    from scipy.integrate import cumulative_trapezoid
    from scipy.stats import qmc

    for name, value in (("num_points", num_points), ("seed", seed)):
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
            raise ValueError(f"{name} must be an integer")
    if num_points <= 0 or seed < 0:
        raise ValueError("num_points must be positive and seed nonnegative")
    values = [radius_mm, height_mm, thickness_mm, bottom_cutoff_mm,
              phi_min_deg, phi_max_deg, azimuth_density_ratio,
              azimuth_weight_center_deg, z_offset_mm]
    if not np.all(np.isfinite(values)):
        raise ValueError("Balanced grid parameters must be finite")
    if radius_mm <= 0 or height_mm <= 0 or thickness_mm < 0 or bottom_cutoff_mm < 0:
        raise ValueError("Radius/height must be positive; thickness/cutoff nonnegative")
    if not -180 <= phi_min_deg < phi_max_deg <= 180 or azimuth_density_ratio < 1:
        raise ValueError("Require -180 <= phi_min < phi_max <= 180 and azimuth ratio >= 1")
    if cap_fraction is not None and (not np.isfinite(cap_fraction) or not 0 <= cap_fraction <= 1):
        raise ValueError("cap_fraction must be None or in [0, 1]")
    R, h, t = float(radius_mm), float(height_mm) / 2, float(thickness_mm)
    c = h / np.hypot(R, h)
    co = (h + t) / np.hypot(R + t, h + t)

    def intersections(mu):
        sine = np.sqrt(np.maximum(0, 1 - mu * mu))
        with np.errstate(divide="ignore"):
            return (np.minimum(R / sine, h / np.abs(mu)),
                    np.minimum((R + t) / sine, (h + t) / np.abs(mu)))

    nodes = np.unique(np.concatenate((np.linspace(-1, 1, 8193),
                       np.cos(np.linspace(0, np.pi, 8193)), [-c, c, -co, co])))
    a, b = intersections(nodes)
    weights = a * b

    def cdf(x, weight):
        result = cumulative_trapezoid(weight, x, initial=0)
        return result / result[-1]

    full_cdf = cdf(nodes, weights)
    side_probability = np.interp(c, nodes, full_cdf) - np.interp(-c, nodes, full_cdf)
    if cap_fraction is not None:
        side_probability = 1 - float(cap_fraction)
        side_mask = np.abs(nodes) <= c
        cap_mask = nodes >= c
        side_nodes, cap_nodes = nodes[side_mask], nodes[cap_mask]
        side_cdf = cdf(side_nodes, weights[side_mask])
        cap_cdf = cdf(cap_nodes, weights[cap_mask])
    phi_nodes = np.linspace(phi_min_deg, phi_max_deg, 16385)
    alpha = 1 / np.sqrt(azimuth_density_ratio)
    delta = np.radians(phi_nodes - azimuth_weight_center_deg) / 2
    phi_cdf = cdf(phi_nodes, alpha / (alpha**2 * np.cos(delta)**2 + np.sin(delta)**2))
    phi_lo, phi_hi = np.ceil(10 * phi_min_deg) / 10, np.floor(10 * phi_max_deg) / 10
    max_r = np.floor(R + t)
    min_z, max_z = np.ceil(z_offset_mm - h - t), np.floor(z_offset_mm + h + t)
    if phi_lo > phi_hi or max_r < 1 or min_z > max_z:
        raise ValueError("No representable robot coordinates in the requested shell")
    sampler = qmc.Halton(d=3, scramble=True, seed=int(seed))
    accepted, seen = [], set()
    draw_limit = max(100000, 200 * num_points)
    drawn = 0
    while len(accepted) < num_points and drawn < draw_limit:
        batch = min(max(256, num_points - len(accepted)), draw_limit - drawn)
        samples = sampler.random(batch)
        drawn += batch
        u, v, w = samples.T
        if cap_fraction is None:
            mu = np.interp(u, full_cdf, nodes)
        else:
            mu = np.empty(batch)
            side = u < side_probability
            if side.any():
                mu[side] = np.interp(u[side] / side_probability, side_cdf, side_nodes)
            if (~side).any():
                cu = (u[~side] - side_probability) / (1 - side_probability)
                mu[~side] = np.where(cu < .5, -1, 1) * np.interp((2 * cu) % 1, cap_cdf, cap_nodes)
        a, b = intersections(mu)
        distance = a + w * (b - a)
        radius = np.clip(np.round(distance * np.sqrt(np.maximum(0, 1 - mu**2))), 0, max_r)
        z = np.clip(np.round(distance * mu + z_offset_mm), min_z, max_z)
        phi = np.clip(np.round(np.interp(v, phi_cdf, phi_nodes), 1), phi_lo, phi_hi)
        if phi_min_deg == -180:
            phi[phi == 180] = -180
        centred_z = z - z_offset_mm
        valid = ((radius >= R) | (np.abs(centred_z) >= h)) & (radius > 0)
        valid &= ~((centred_z <= -h) & (radius <= bottom_cutoff_mm))
        for r, angle, robot_z in zip(radius[valid], phi[valid], z[valid]):
            key = (int(r), int(round(angle * 10)), int(robot_z))
            if key not in seen:
                seen.add(key)
                accepted.append((int(r), angle, int(robot_z)))
                if len(accepted) == num_points:
                    break
    if len(accepted) != num_points:
        raise ValueError(f"Balanced grid exhausted {draw_limit} draws: accepted {len(accepted)} of {num_points} unique positions")
    result = pd.DataFrame(accepted, columns=["r_xy_mm", "phi_deg", "z_mm"])
    result.attrs.update(radius_mm=R, center_z_mm=z_offset_mm, bottom_cutoff_mm=bottom_cutoff_mm,
                        inner_half_height_mm=h, method="balanced", seed=int(seed), cap_fraction_eff=1 - side_probability)
    return result


def generate_measurement_grid(
    cyl_radius_mm=None,
    cyl_height_mm=None,
    num_points=1000,
    wall_thickness_mm=50.0,
    bottom_cutoff_mm=None,
    cap_fraction=None,
    P_side=0.5,
    P_caps=0.5,
    generate_reverse_spiral=True,
    z_rotation_deg=90.0,
    flip_poles=False,
    z_midpoint_zero=False,
    phi_min_deg=-180.0,
    phi_max_deg=180.0,
    azimuth_density_ratio=1.0,
    azimuth_weight_center_deg=0.0,
    tweeter_pos=None,
    additional_positions=None,
    ref_origin_pos=None,
    baffle_bot_l_pos=None,
    baffle_top_l_pos=None,
    baffle_top_r_pos=None,
    top_crit_pos=None,
    bot_crit_pos=None,
    seed=42
):
    z_offset_mm = None
    # If valid waypoints are provided, calculate geometry and override manual settings
    if top_crit_pos is not None and bot_crit_pos is not None:
        geom = calculate_geometry_from_cylindrical_waypoints(top_crit_pos, bot_crit_pos)
        cyl_radius_mm = geom['cyl_radius_mm']
        cyl_height_mm = geom['cyl_height_mm']
        bottom_cutoff_mm = geom['bottom_cutoff_mm']
        z_offset_mm = geom['z_offset_mm']

    if cyl_radius_mm is None or cyl_height_mm is None or bottom_cutoff_mm is None:
        raise ValueError("Grid geometry missing: provide cyl_radius_mm, cyl_height_mm, and bottom_cutoff_mm OR top/bot waypoints.")

    if z_offset_mm is None:
        z_offset_mm = 0.0 if z_midpoint_zero else cyl_height_mm / 2 + wall_thickness_mm
    return generate_balanced_cylinder(
        cyl_radius_mm, cyl_height_mm, num_points, wall_thickness_mm,
        bottom_cutoff_mm, cap_fraction, phi_min_deg, phi_max_deg,
        azimuth_density_ratio, azimuth_weight_center_deg, z_offset_mm, seed)


if __name__ == "__main__":
    from grid_generator.grid_optimizer import optimize_grid
    from grid_generator.config_grid import (
        optimizer_enabled,
        OUTPUT_GRID_GEN,
        cyl_radius_mm,
        cyl_height_mm,
        num_points,
        cap_fraction,
        wall_thickness_mm,
        bottom_cutoff_mm,
        z_midpoint_zero,
        phi_min_deg,
        phi_max_deg,
        azimuth_density_ratio,
        azimuth_weight_center_deg,
        top_crit_pos,
        bot_crit_pos
    )

    grid = generate_measurement_grid(
        cyl_radius_mm=cyl_radius_mm,
        cyl_height_mm=cyl_height_mm,
        num_points=num_points,
        wall_thickness_mm=wall_thickness_mm,
        bottom_cutoff_mm=bottom_cutoff_mm,
        cap_fraction=cap_fraction,
        z_midpoint_zero=z_midpoint_zero,
        phi_min_deg=phi_min_deg,
        phi_max_deg=phi_max_deg,
        azimuth_density_ratio=azimuth_density_ratio,
        azimuth_weight_center_deg=azimuth_weight_center_deg,
        top_crit_pos=top_crit_pos,
        bot_crit_pos=bot_crit_pos
    )

    if optimizer_enabled:
        grid, _ = optimize_grid(grid)
    grid.to_csv(OUTPUT_GRID_GEN, index=False)
    logger.info(
        f"Saved {OUTPUT_GRID_GEN} "
        f"(phi {phi_min_deg:.1f}…{phi_max_deg:.1f}°, mm units)"
    )
