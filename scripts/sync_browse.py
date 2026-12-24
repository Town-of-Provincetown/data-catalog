"""Copy or verify the pinned Design System Browse files without network access."""

import argparse
from pathlib import Path
import subprocess

VENDOR = Path(__file__).resolve().parents[1] / "browser/explore/vendor"
SOURCE = "https://github.com/Town-of-Provincetown/design-system/tree/"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--revision", help="Design System revision to adopt")
    args = parser.parse_args()

    def git(*command):
        return subprocess.check_output(["git", "-C", args.checkout, *command])

    revision = args.revision or (VENDOR / "SOURCE.txt").read_text().strip().split("/")[-1]
    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    files = {
        path.split("/")[-1]: git("show", f"{commit}:{path}")
        for path in ("kit/v1/browse.js", "kit/v1/browse.css", "LICENSE")
    }
    files["SOURCE.txt"] = (SOURCE + commit + "\n").encode()
    for name, data in files.items():
        target = VENDOR / name
        if args.check:
            if not target.is_file() or target.read_bytes() != data:
                raise SystemExit(f"Browse mismatch in {target}")
        else:
            target.write_bytes(data)


if __name__ == "__main__":
    main()
