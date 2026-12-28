"""One wakeup for an entire run. No agent or accelerator is reserved while waiting."""

import argparse
import json
import os
import time
from pathlib import Path

from sb_storage import write_json


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--wait", type=int, required=True)
    args = p.parse_args()
    paths = [Path(d) for d in json.loads(os.environ["SIMBRIDGE_LOCAL_ONLY"])]
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline:
        if paths and all((d / "done").exists() for d in paths):
            break
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    write_json(args.out, {"live": [str(d) for d in paths if (d / "train.log").exists() and not (d / "done").exists()]})


if __name__ == "__main__":
    main()
