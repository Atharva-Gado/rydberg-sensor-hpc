"""Copy terminal campaign records, compressing small raw logs and excluding fields."""
import argparse
import hashlib
import json
import shutil
import tarfile
from pathlib import Path


def export_campaign(source, destination):
    state = json.loads((source / "state.json").read_text())
    if state["status"] in ("running", "pending"):
        raise ValueError(f"Refusing a mutable campaign snapshot: {source}")
    destination.mkdir(parents=True, exist_ok=False)
    for path in source.iterdir():
        if path.is_file() and path.suffix in (".json", ".jsonl", ".csv", ".log"):
            shutil.copy2(path, destination / path.name)
    raw = [p for name in ("inputs", "cases") for p in (source / name).rglob("*")
           if p.is_file() and p.suffix in (".json", ".jsonl", ".csv", ".log", ".txt")]
    with tarfile.open(destination / "raw-records.tar.gz", "w:gz") as archive:
        for path in sorted(raw):
            archive.add(path, arcname=str(path.relative_to(source)), recursive=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path)
    parser.add_argument("--pilots", type=Path, nargs="*", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verification", type=Path, help="Directory containing only verification records to retain.")
    args = parser.parse_args()
    if not args.study and not args.pilots:
        parser.error("Provide a study or pilots.")
    if args.study:
        status = json.loads((args.study / "study-status.json").read_text())
        if status["status"] not in ("completed", "failed", "interrupted"):
            parser.error("Study must be terminal before export.")
    args.output.mkdir(parents=True, exist_ok=False)
    for pilot in args.pilots:
        export_campaign(pilot, args.output / pilot.name)
    if args.study:
        target = args.output / "study"
        target.mkdir()
        for path in args.study.iterdir():
            if path.is_file() and path.suffix in (".json", ".log"):
                shutil.copy2(path, target / path.name)
            elif path.is_dir() and (path / "state.json").exists():
                export_campaign(path, target / path.name)
    if args.verification:
        shutil.copytree(args.verification, args.output / "verification")
    files = sorted(p for p in args.output.rglob("*") if p.is_file())
    (args.output / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(args.output)}\n" for p in files))
    print(json.dumps({"files":len(files), "bytes":sum(p.stat().st_size for p in files)}))


if __name__ == "__main__":
    main()
