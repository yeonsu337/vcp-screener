"""Weekly: rebuild web/public/data/us_universe.json (liquid US common stocks)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from screener import load_config, refresh_us_universe  # noqa: E402

if __name__ == "__main__":
    liquid = refresh_us_universe(load_config()["markets"]["US"]["exchanges"])
    print(f"{len(liquid)} liquid US common stocks saved")
