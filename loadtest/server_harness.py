"""
Isolated test server launcher for loadtest benchmarks.

Guarantees:
  - Uses a copy of backend/local.db in loadtest/runtime/test_local.db
  - Uses separate test storage in loadtest/runtime/storage_data
  - Mocks google.genai.Client so zero Gemini API quota is used
  - Makes ZERO edits to application code
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
RUNTIME_DIR = Path(__file__).resolve().parent / "runtime"


class _MockGenaiModels:
    call_count: int = 0

    def generate_content(self, model: str = "", contents: str = "", config=None):
        _MockGenaiModels.call_count += 1
        prompt_str = str(contents)
        # Semantic grouping prompt expects a JSON array of groups
        if "VALUE COUNTS FOR" in prompt_str or "Return ONLY a JSON array" in prompt_str:
            text = "[]"
        else:
            # Main suggestions prompt expects {"suggestions": [...], "general_notes": [...]}
            text = json.dumps({
                "suggestions": [],
                "general_notes": ["Mocked Gemini response (loadtest harness, 0 quota used)."],
            })
        cand = SimpleNamespace(
            content=SimpleNamespace(parts=[SimpleNamespace(text=text, function_call=None)])
        )
        return SimpleNamespace(text=text, candidates=[cand])


class MockGenaiClient:
    def __init__(self, *args, **kwargs) -> None:
        self.models = _MockGenaiModels()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Datalyst backend with copied DB, separate storage, and mocked Gemini")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--reset-db", action="store_true", help="Recopy backend/local.db and wipe test storage_data")
    parser.add_argument("--db-name", default="test_local.db")
    parser.add_argument("--storage-name", default="storage_data")
    parser.add_argument("--pid-file", default="")
    args = parser.parse_args()

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    db_path = RUNTIME_DIR / args.db_name
    storage_path = RUNTIME_DIR / args.storage_name

    src_db = BACKEND_DIR / "local.db"
    if args.reset_db or not db_path.exists():
        if src_db.exists():
            shutil.copy2(src_db, db_path)
        else:
            db_path.unlink(missing_ok=True)
        if storage_path.exists():
            shutil.rmtree(storage_path, ignore_errors=True)

    storage_path.mkdir(parents=True, exist_ok=True)

    # Set env vars BEFORE importing app.* so database.py & main.py load_dotenv() preserve them
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["GEMINI_API_KEY"] = "mock-loadtest-gemini-key"
    os.environ.setdefault("ALLOWED_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173")

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    # Add backend to sys.path and run with cwd inside runtime/ so relative ./storage_data is isolated
    sys.path.insert(0, str(BACKEND_DIR))
    os.chdir(RUNTIME_DIR)

    # Mock Gemini SDK before importing app modules
    import google.genai as genai_mod
    genai_mod.Client = MockGenaiClient

    import app.storage as storage_mod
    storage_mod._storage_instance = storage_mod.LocalStorage(str(storage_path))

    import app.main as main_mod
    main_mod.genai.Client = MockGenaiClient

    if args.pid_file:
        Path(args.pid_file).write_text(str(os.getpid()), encoding="utf-8")

    print(
        f"[harness] PID={os.getpid()} port={args.port} db={db_path} "
        f"storage={storage_path} gemini_mock=ACTIVE",
        flush=True,
    )

    import uvicorn
    uvicorn.run(
        main_mod.app,
        host=args.host,
        port=args.port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
