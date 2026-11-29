#!/usr/bin/env python3
"""Lab walkthrough entry point: `poll` (default; timer and path unit) or `ideas [--force]`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import logging
import signal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("lab")


def _on_sigterm(signum, frame):  # noqa: ARG001
    """Turn SIGTERM (systemd stop) into SystemExit so the job can put its file back in the queue."""
    raise SystemExit(128 + signum)


def _consume_request() -> bool:
    """Delete data/lab.request before anything that can fail (config, imports): while it exists the path unit
    keeps re-triggering this job. True if it was there (a /lab check or redo asked for a run now)."""
    from cybershorts.config import _app_dir

    req = _app_dir() / "data" / "lab.request"
    existed = req.exists()
    try:
        req.unlink(missing_ok=True)
    except OSError:
        pass
    return existed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    poll = sub.add_parser("poll", help="check the share and process one recording (default)")
    poll.add_argument("--on-demand", action="store_true", help="ignore the login-failure backoff")
    ideas = sub.add_parser("ideas", help="send this week's lab video ideas")
    ideas.add_argument("--force", action="store_true", help="even if this week's ideas were already sent")
    args = ap.parse_args(argv)
    requested = _consume_request() if args.cmd != "ideas" else False

    from cybershorts import lab, lab_ideas
    from cybershorts.config import load

    signal.signal(signal.SIGTERM, _on_sigterm)
    cfg = load()
    try:
        if args.cmd == "ideas":
            lab_ideas.run(cfg, force=args.force)
            return 0
        return lab.run(cfg, on_demand=bool(getattr(args, "on_demand", False)) or requested)
    except Exception:  # noqa: BLE001
        log.exception("lab job failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
