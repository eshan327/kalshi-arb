"""Verify the published secondary studies from their bundled historical inputs."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent


def main():
    manifest = json.loads((HERE / "checks.json").read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=sorted(manifest), nargs="?")
    choice = parser.parse_args().study
    for name in [choice] if choice else sorted(manifest):
        archive = HERE / (name + ".zip")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != manifest[name]:
            raise ValueError(f"Changed validation archive: {name}")
        with TemporaryDirectory(prefix="apex-replay-") as directory:
            with ZipFile(archive) as z:
                z.extractall(directory)
            env = dict(
                os.environ,
                PYTHONPATH=os.pathsep.join(
                    map(str, (HERE.parent, HERE.parents[1] / "src"))
                ),
            )
            print(name, flush=True)
            subprocess.run(
                [sys.executable, "replay.py"], cwd=directory, env=env, check=True
            )


if __name__ == "__main__":
    main()
