import argparse
import json
import math
from pathlib import Path


def prepare(config_path, output_dir):
    with open(config_path) as stream:
        cfg = json.load(stream)

    if cfg.get("schema_version") != 1:
        raise ValueError("Expected schema_version = 1")

    # Octave variable: (JSON section, JSON field)
    mapping = {
        "L": ("geometry", "slot_length_mm"),
        "gap": ("geometry", "slot_gap_mm"),
        "height": ("geometry", "height_mm"),
        "rail_width": ("geometry", "rail_width_mm"),
        "eps_si": ("material", "silicon_relative_permittivity"),
        "sigma_si": ("material", "silicon_conductivity_S_per_m"),
        "f0": ("excitation", "center_frequency_hz"),
        "fc": ("excitation", "cutoff_frequency_hz"),
        "max_steps": ("numerics", "max_timesteps"),
        "end_criteria": ("numerics", "end_criteria"),
        "threads": ("numerics", "threads"),
        "dx": ("numerics", "mesh_step_mm"),
        "dy_slot": ("numerics", "slot_mesh_step_mm"),
        "air": ("numerics", "air_clearance_mm"),
        "source_air": ("numerics", "source_clearance_mm"),
        "pml_cells": ("numerics", "pml_cells"),
        "margin_x": ("sampling", "x_edge_margin_mm"),
        "margin_y": ("sampling", "y_edge_margin_mm"),
        "z_fraction": ("sampling", "z_fraction_of_height"),
    }

    values = {}
    for name, (section, field) in mapping.items():
        value = cfg[section][field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{section}.{field} must be numeric")
        if not math.isfinite(value):
            raise ValueError(f"{section}.{field} must be finite")
        if value < 0 or (value == 0 and name != "sigma_si"):
            raise ValueError(f"{section}.{field} has an invalid value")
        values[name] = value

    for name in ("max_steps", "threads", "pml_cells"):
        if values[name] != int(values[name]):
            raise ValueError(f"{name} must be an integer")

    if not 0 < values["end_criteria"] < 1:
        raise ValueError("end_criteria must lie between 0 and 1")
    if not 0 < values["z_fraction"] < 1:
        raise ValueError("Sampling plane must lie inside the slot height")
    if values["fc"] >= values["f0"]:
        raise ValueError("This initial interface requires fc < f0")
    if values["eps_si"] < 1:
        raise ValueError("This model requires silicon permittivity >= 1")
    if values["air"] - values["source_air"] < 2 * values["dx"]:
        raise ValueError("Leave at least two mesh steps between source and PML")
    if values["source_air"] < 2 * values["dx"]:
        raise ValueError("Leave at least two mesh steps around the rails")
    if 2 * values["margin_x"] >= values["L"]:
        raise ValueError("The x sampling margins leave no sensing region")
    if 2 * values["margin_y"] >= values["gap"]:
        raise ValueError("The y sampling margins leave no sensing region")
    if values["gap"] / values["dy_slot"] < 8:
        raise ValueError("Use at least eight cells across the slot")

    # Require a new directory; never overwrite an existing case.
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=False)

    with open(destination / "input.json", "w") as stream:
        json.dump(cfg, stream, indent=2, allow_nan=False)
        stream.write("\n")

    with open(destination / "params.m", "w") as stream:
        stream.write("% Generated numeric parameters; lengths in mm.\n")
        for name, value in values.items():
            stream.write(f"{name} = {value:.17g};\n")

    print(f"Input checks passed. Prepared: {destination}")
    print("No model generated and no solver launched.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    parser.add_argument("output_dir")
    args = parser.parse_args()
    prepare(args.config, args.output_dir)
