#!/usr/bin/env bash
# User-level x86_64 Linux install: no sudo, containers, or host package changes.
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || {
    echo 'This installer requires x86_64 Linux with apt-get and dpkg-deb.' >&2
    exit 1
}
mkdir -p "$project_dir/environment"
cd "$project_dir/environment"
if [[ ! -f ubuntu22/var/lib/dpkg/status ]]; then
    base_url=https://cdimage.ubuntu.com/ubuntu-base/releases/22.04/release
    archive=ubuntu-base-22.04.5-base-amd64.tar.gz
    curl -fL --retry 2 "$base_url/$archive" -o "$archive"
    curl -fL --retry 2 "$base_url/SHA256SUMS" -o ubuntu-SHA256SUMS
    grep " $archive\$\| \*$archive\$" ubuntu-SHA256SUMS | sha256sum -c -
    mkdir -p ubuntu22
    tar --no-same-owner -xzf "$archive" -C ubuntu22 --exclude='./dev/*'
fi
printf '%s\n' \
    'deb http://archive.ubuntu.com/ubuntu jammy main universe' \
    'deb http://archive.ubuntu.com/ubuntu jammy-updates main universe' \
    'deb http://security.ubuntu.com/ubuntu jammy-security main universe' \
    > ubuntu22/etc/apt/sources.list
mkdir -p apt-lists/partial deb/partial
opts=(
    -o "Dir::Etc::sourcelist=$PWD/ubuntu22/etc/apt/sources.list"
    -o Dir::Etc::sourceparts=- -o Dir::Etc::main=- -o Dir::Etc::parts=-
    -o "Dir::State::lists=$PWD/apt-lists"
    -o "Dir::State::status=$PWD/ubuntu22/var/lib/dpkg/status"
    -o "Dir::State::extended_states=$PWD/apt-extended-states"
    -o "Dir::Cache::archives=$PWD/deb"
    -o Debug::NoLocking=1 -o "APT::Sandbox::User=$(id -un)"
)
apt-get "${opts[@]}" update
apt-get "${opts[@]}" --download-only --no-install-recommends -y install \
    openems=0.0.35+git20190103.6a75e98+dfsg.1-3.1build1 \
    octave=6.4.0-2 \
    octave-openems=0.0.35+git20190103.6a75e98+dfsg.1-3.1build1
for package in deb/*.deb; do
    dpkg-deb -x "$package" ubuntu22
done
for package in deb/*.deb; do
    dpkg-deb --show "$package"
done > packages.tsv
sha256sum deb/*.deb > package-sha256.txt
python3 "$project_dir/scripts/configure_native_environment.py"
bash "$project_dir/scripts/local_env.sh" octave --no-gui --quiet --eval \
    "disp(version); addpath('scripts'); load_openems; assert(exist('InitFDTD', 'file') == 2); assert(exist('InitCSX', 'file') == 2); assert(exist('h5readatt_octave', 'file') == 3);"
