"""Local/server daemon scheduler: runs ArxivDigest-Pro every day at 08:00 Asia/Shanghai."""
import argparse
import logging
import os
import sys

import pytz
import yaml
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from action import run_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("arxiv_scheduler")


def main() -> None:
    parser = argparse.ArgumentParser(description="ArxivDigest-Pro 每日定时推送守护进程")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument(
        "--run-now",
        action="store_true",
        help="启动时立即执行一次，然后再进入每日定时调度",
    )
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    sched_cfg = cfg.get("schedule", {})
    tz_name = sched_cfg.get("timezone", "Asia/Shanghai")
    hour = int(sched_cfg.get("hour", 8))
    minute = int(sched_cfg.get("minute", 0))
    tz = pytz.timezone(tz_name)

    def job() -> None:
        logger.info("Scheduled daily ArxivDigest-Pro job triggered.")
        try:
            run_pipeline(config_path=args.config)
        except Exception as err:
            logger.exception("Scheduled job failed: %s", err)

    if args.run_now:
        job()

    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(
        job,
        CronTrigger(hour=hour, minute=minute, timezone=tz),
        id="daily_arxiv_digest",
        max_instances=1,
        misfire_grace_time=1800,
    )
    logger.info(
        "Scheduler started. Next daily push will run at %02d:%02d (%s). Press Ctrl+C to stop.",
        hour,
        minute,
        tz_name,
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
