"""python -m minions [--config FILE] [--once]"""

import argparse
import asyncio
import json
import logging
import signal
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from minions import service  # noqa: E402
from netwatch.service import load_env  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m minions", description="Minions display: every Claude and Codex session on your machines")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--once", action="store_true", help="ask every machine once, print the snapshot as JSON and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    load_env(Path(args.config).resolve().parent / ".env")
    with open(args.config) as f:
        cfg = yaml.safe_load(f) or {}
    if args.once:
        print(json.dumps(asyncio.run(service.once(cfg)), indent=1, default=str))
        return
    if not (cfg.get("minions") or {}).get("enabled"):
        sys.exit("minions is off: set minions.enabled in %s" % args.config)

    async def until_stopped() -> None:
        loop, me = asyncio.get_running_loop(), asyncio.current_task()
        for s in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(s, me.cancel)
        try:
            await service.run(cfg)
        except asyncio.CancelledError:
            logging.getLogger("minions").info("stopped")
    asyncio.run(until_stopped())


if __name__ == "__main__":
    main()
