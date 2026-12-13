"""Build a native Tauri .deb with ABI dependencies derived on the build host."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

DESKTOP = Path(__file__).resolve().parent
CONFIG = DESKTOP / "src-tauri/tauri.deb.conf.json"
TARGET = "x86_64-unknown-linux-gnu"


def build() -> None:
    os.chdir(DESKTOP)
    if subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip() != "amd64":
        raise SystemExit("Build this package on an amd64 Debian-family Linux host.")

    tauri = ["npm", "run", "tauri", "--"]
    subprocess.run(
        [*tauri, "build", "--no-bundle", "--ci", "--target", TARGET, "--config", str(CONFIG)],
        check=True,
    )
    metadata = subprocess.check_output(
        [
            "cargo",
            "metadata",
            "--no-deps",
            "--format-version=1",
            "--manifest-path",
            "src-tauri/Cargo.toml",
        ],
        text=True,
    )
    binary = Path(json.loads(metadata)["target_directory"]) / TARGET / "release/gaia-desktop"

    # dpkg-shlibdeps expects a Debian source control file. Use a private staging
    # directory; no build-time metadata or dependency list is written to the checkout.
    with tempfile.TemporaryDirectory() as temp:
        debian = Path(temp) / "debian"
        debian.mkdir()
        (debian / "control").write_text(
            "Source: gaia-mission-control\n\nPackage: gaia-mission-control\nArchitecture: amd64\n"
        )
        deps = subprocess.check_output(
            ["dpkg-shlibdeps", "-O", f"-e{binary}"],
            cwd=temp,
            text=True,
        ).strip()
    prefix = "shlibs:Depends="
    if not deps.startswith(prefix) or not deps[len(prefix) :]:
        raise SystemExit("dpkg-shlibdeps did not produce runtime dependencies")

    config = json.loads(CONFIG.read_text())
    # Keep the runtime dependency of Tauri's bundled libgsttauriasset.so,
    # which is loaded as a plugin rather than linked into the main executable.
    config["bundle"]["linux"]["deb"]["depends"].extend(deps[len(prefix) :].split(", "))
    subprocess.run(
        [
            *tauri,
            "bundle",
            "--ci",
            "--target",
            TARGET,
            "--bundles",
            "deb",
            "--config",
            json.dumps(config),
        ],
        check=True,
    )


if __name__ == "__main__":
    build()
