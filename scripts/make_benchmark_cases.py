"""Prepare a small scheduling workload from the two existing rail designs."""
import argparse
import json
from pathlib import Path

from campaign_common import write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("benchmarks/coarse"))
    parser.add_argument("--mesh-step", type=float, default=0.5)
    parser.add_argument("--long-first", choices=("2.0", "2.5"), default="2.5")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    args.output.mkdir(parents=True, exist_ok=False)
    configs = {}
    for width, filename in (("2.0", "slot_baseline.json"), ("2.5", "slot_railwidth_2p5_long.json")):
        cfg = json.loads((root / "configs" / filename).read_text())
        cfg["numerics"].update(mesh_step_mm=args.mesh_step, max_timesteps=60000, threads=2)
        name = f"rail_{width.replace('.', 'p')}.json"
        write_json(args.output / name, cfg)
        configs[width] = name
    first = args.long_first
    second = "2.0" if first == "2.5" else "2.5"
    cases = [{"id": f"rail_{w.replace('.', 'p')}_r{rep}", "config": configs[w]}
             for rep in (1, 2) for w in (first, second)]
    write_json(args.output / "cases.json", {"schema_version": 1,
               "label": "Coarse-grid scheduling benchmark: two designs, two repetitions each",
               "scope": "Scheduling only; not a physically validated optimization study.",
               "cases": cases})
    write_json(args.output / "pilot.json", {"schema_version": 1, "label": "Coarse-grid pilot",
               "cases": [{"id": "pilot_2p0", "config": configs["2.0"]},
                         {"id": "pilot_2p5", "config": configs["2.5"]}]})


if __name__ == "__main__":
    main()
