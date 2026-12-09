from __future__ import annotations

import os

import uvicorn


if __name__ == "__main__":
    uvicorn.run(
        "backend.app:app", host=os.environ.get("BACKEND_HOST") or "0.0.0.0",
        port=int(os.environ.get("BACKEND_PORT") or "8000"), timeout_graceful_shutdown=5,
    )
