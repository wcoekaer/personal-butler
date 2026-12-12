"""python -m netwatch [--config FILE] [--once]"""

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

from netwatch import service  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m netwatch", description="Network display: service and checks")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--once", action="store_true", help="poll everything once, print the snapshot as JSON and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    logging.getLogger("aiohttp.client").setLevel(logging.WARNING)
    service.load_env(Path(args.config).resolve().parent / ".env")
    with open(args.config) as f:
        cfg = yaml.safe_load(f) or {}
    if args.once:
        print(json.dumps(asyncio.run(service.once(cfg)), indent=1, default=str))
        return
    if not (cfg.get("netwatch") or {}).get("enabled"):
        sys.exit("netwatch is off: set netwatch.enabled in %s" % args.config)

    async def until_stopped() -> None:
        loop, me = asyncio.get_running_loop(), asyncio.current_task()
        for s in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(s, me.cancel)
        try:
            await service.run(cfg)
        except asyncio.CancelledError:
            logging.getLogger("netwatch").info("stopped")
    asyncio.run(until_stopped())


if __name__ == "__main__":
    main()
