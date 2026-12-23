from __future__ import annotations

import signal
from threading import Event

from app.db.session import engine
from app.services.commentary_worker import CommentaryWorker


def main() -> None:
    """Run the standalone asynchronous AI commentary worker."""
    stop_event = Event()

    def request_shutdown(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)
    worker = CommentaryWorker(engine)
    worker.run_forever(stop_event)


if __name__ == "__main__":
    main()
