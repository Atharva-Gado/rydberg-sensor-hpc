"""Template for the lab HFSS or PyAEDT runner.

Copy this file to ``simulations/lab_hfss.py`` and replace ``run_slot``.
Point ``simulations/hfss_config.json`` at that copy. The batch workflow
imports the named function and passes one slot width plus the config
mapping. It expects the electric-field magnitudes below.

This file does not open HFSS. Calling it records an error and does not
substitute placeholder fields.

Each parallel job receives its own writable directory in
``settings["work_dir"]`` (``jobs/NNNN/work``). That key is not part of the
JSON config. Copy the model into that directory and solve the copy. A job
must not open the shared project file for writing, because a modified
``.aedt`` cannot be shared by jobs that run at the same time.

Input
    slot_width_mm: slot width in millimeters, between 0 and 10.
    settings: the JSON config, including the model, setup, and design keys
    below, plus work_dir for this job only.

Output
    A mapping with numeric magnitudes:
        mean_E_V_per_m
        max_E_V_per_m
    Numpy scalars are accepted. Strings, missing keys, and non-finite
    values are rejected.
"""

from collections.abc import Mapping


def run_slot(slot_width_mm: float, settings: Mapping[str, object]) -> dict[str, float]:
    """Solve one slot width. Replace this body with the lab runner.

    TODO(lab): runner — replace this body with the HFSS or PyAEDT call.
    TODO(lab): model — open settings["model"] as the read-only source project.
    TODO(lab): design — activate settings["design"].
    TODO(lab): setup — solve settings["setup"].
    TODO(lab): output fields — return mean_E_V_per_m and max_E_V_per_m
    for the solved project.

    Copy the source project into settings["work_dir"] before changing it.
    Do not write the shared .aedt that other jobs still have to read.
    """
    model = settings.get("model", "")
    work_dir = settings.get("work_dir", "")
    raise NotImplementedError(
        "lab HFSS adapter is not connected "
        f"(slot_width_mm={slot_width_mm}, model={model}, work_dir={work_dir}). "
        "Fill the TODO(lab) markers in simulations/lab_hfss.py. "
        "Copy the model into work_dir and solve that private .aedt. "
        "Fake results are not substituted."
    )
