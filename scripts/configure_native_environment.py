"""Create wrappers for an extracted Ubuntu 22.04 openEMS installation."""

from pathlib import Path


def main():
    project = Path(__file__).resolve().parents[1]
    environment = project / "environment"
    root = environment / "ubuntu22"
    for relative in ("usr/bin/openEMS", "usr/bin/octave-cli",
                     "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"):
        if not (root / relative).is_file():
            raise SystemExit(f"Missing runtime file: {root / relative}")
    packages = root / "usr/share/octave/packages"
    package_paths = [p for name in ("csxcad-*", "openems-*") for p in packages.glob(name)]
    if len(package_paths) != 2:
        raise SystemExit("Expected exactly one CSXCAD and one openEMS Octave package.")
    extensions = list((root / "usr/lib/x86_64-linux-gnu/octave/packages").glob(
        "openems-*/x86_64-*/h5readatt_octave.oct"))
    if len(extensions) != 1:
        raise SystemExit("Expected the packaged Octave HDF5 attribute reader.")

    binary_dir = environment / "bin"
    binary_dir.mkdir(exist_ok=True)
    wrapper = '''#!/usr/bin/env bash
set -euo pipefail
environment_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
root="$environment_dir/ubuntu22"
library_path="$root/usr/lib/x86_64-linux-gnu:$root/lib/x86_64-linux-gnu:$root/usr/lib/x86_64-linux-gnu/blas:$root/usr/lib/x86_64-linux-gnu/lapack:$root/usr/lib/x86_64-linux-gnu/octave/6.4.0:$root/usr/lib/x86_64-linux-gnu/openmpi/lib:$root/usr/lib"
export OCTAVE_HOME="$root/usr"
export OCTAVE_EXEC_HOME="$root/usr"
package_dirs=("$root"/usr/share/octave/packages/csxcad-* "$root"/usr/share/octave/packages/openems-* "$root"/usr/lib/x86_64-linux-gnu/octave/packages/openems-*/x86_64-*)
export OPENEMS_OCTAVE_PATH="${package_dirs[0]}:${package_dirs[1]}:${package_dirs[2]}"
exec "$root/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2" \\
    --inhibit-cache --library-path "$library_path" "$root/usr/bin/BINARY" "$@"
'''
    for name, binary in (("openEMS", "openEMS"), ("octave", "octave-cli")):
        path = binary_dir / name
        path.write_text(wrapper.replace("BINARY", binary))
        path.chmod(0o700)
    (environment / "ready").write_text("Native Ubuntu 22.04 runtime wrappers configured.\n")
    print(f"Configured native runtime at {environment}")


if __name__ == "__main__":
    main()
