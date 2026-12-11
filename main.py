"""Start the investigator service: python main.py  (port $PORT, default 8000)."""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("investigator.server:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                log_level="info", timeout_keep_alive=900)
