"""Worker entry point: ``python -m app.worker``."""

from app.orchestrator.worker import run_worker

if __name__ == "__main__":
    run_worker()
