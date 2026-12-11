"""Start the investigator service: python main.py  (port $PORT, default 8000)."""
import os
import pathlib

import uvicorn


def load_dotenv(path: pathlib.Path) -> None:
    """Read KEY=VALUE lines from .env without overriding variables already set."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


if __name__ == "__main__":
    load_dotenv(pathlib.Path(__file__).resolve().parent / ".env")
    uvicorn.run("investigator.server:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                log_level="info", timeout_keep_alive=900)
