"""Run lint + tests. Same as `make check`, for machines without make (e.g. Windows)."""

import subprocess
import sys

STEPS = [
    [sys.executable, "-m", "ruff", "check", "."],
    [sys.executable, "-m", "ruff", "format", "--check", "."],
    [sys.executable, "-m", "pytest"],
]


def main() -> int:
    for cmd in STEPS:
        print(f"\n$ {' '.join(cmd[1:])}", flush=True)
        result = subprocess.run(cmd)
        if result.returncode != 0:
            print(f"\ncheck FAILED at: {' '.join(cmd[1:])}")
            return result.returncode
    print("\ncheck passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
