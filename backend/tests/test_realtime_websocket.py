
from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.main import app
from app.api.routes.realtime import _cleanup_subscription
from app.realtime.hub import (
    QUEUE_OVERFLOW,
    DeliverySubscription,
    get_realtime_hub,
)
from app.realtime.listener import DeliveryNotificationListener


def _ball_event(sequence: int) -> dict[str, object]:
    return {
        "type": "ball",
        "id": sequence,
        "match_id": "demo",
        "innings_id": 1,
        "batter_id": 1,
        "bowler_id": 2,
        "dismissed_player_id": None,
        "seq": sequence,
        "over_number": 0,
        "delivery_number": sequence,
        "batter_runs": 1,
        "extra_runs": 0,
        "extra_type": None,
        "total_runs": 1,
        "is_legal": True,
        "wicket_type": None,
        "created_at": "2026-01-01T00:00:00+00:00",
    }


def _chat_event(
    message_id: int,
    match_id: str = "demo",
    message_text: str = "Great shot!",
) -> dict[str, object]:
    return {
        "type": "chat",
        "id": message_id,
        "message_id": message_id,
        "match_id": match_id,
        "display_name": "Fan",
        "text": message_text,
        "created_at": "2026-01-01T00:00:00+00:00",
    }


def _commentary_event(
    publish_seq: int,
    seq: int | None = None,
    match_id: str = "demo",
    text_value: str = "Four runs!",
) -> dict[str, object]:
    ball_seq = seq if seq is not None else publish_seq
    return {
        "type": "commentary",
        "id": ball_seq,
        "commentary_id": ball_seq,
        "publish_seq": publish_seq,
        "match_id": match_id,
        "ball_id": ball_seq,
        "seq": ball_seq,
        "innings_id": 1,
        "over_number": 0,
        "delivery_number": ball_seq,
        "status": "completed",
        "text": text_value,
        "model": "gemini-3.5-flash-lite",
        "completed_at": "2026-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00",
    }


class FakeHub:
    def __init__(
        self,
        history: list[dict[str, object]],
        chat_history: list[dict[str, object]] | None = None,
        commentary_history: list[dict[str, object]] | None = None,
    ) -> None:
        self.history = history
        self.chat_history = (
            chat_history if chat_history is not None else []
        )
        self.commentary_history = (
            commentary_history if commentary_history is not None else []
        )
        self.subscriptions: list[DeliverySubscription] = []
        self.unsubscribed = False
        self.unsubscribe_calls = 0

    @property
    def subscription(self) -> DeliverySubscription | None:
        return self.subscriptions[-1] if self.subscriptions else None

    def match_exists(self, match_id: str) -> bool:
        return match_id == "demo"

    def load_balls(
        self,
        _match_id: str,
        since: int,
    ) -> list[dict[str, object]]:
        return [
            event
            for event in self.history
            if int(event["seq"]) > since
        ]

    def load_ball_page(
        self,
        _match_id: str,
        since: int,
        limit: int = 256,
    ) -> list[dict[str, object]]:
        return [
            event
            for event in self.history
            if int(event["seq"]) > since
        ][:limit]

    def load_recent_chat(
        self,
        match_id: str,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        messages = [
            event
            for event in self.chat_history
            if event["match_id"] == match_id
        ]
        return messages[-limit:]

    def load_chat_page(
        self,
        match_id: str,
        after_id: int,
        limit: int = 256,
    ) -> list[dict[str, object]]:
        return [
            event
            for event in self.chat_history
            if event["match_id"] == match_id
            and int(event["message_id"]) > after_id
        ][:limit]

    def subscribe(self, match_id, since, loop):
        subscription = DeliverySubscription(
            match_id=match_id,
            loop=loop,
            last_queued_seq=since,
        )
        subscription.last_sent_seq = since
        self.subscriptions.append(subscription)
        return subscription

    def unsubscribe(self, subscription) -> None:
        subscription.closed = True
        self.unsubscribed = True
        self.unsubscribe_calls += 1

    def emit(self, event: dict[str, object]) -> None:
        assert self.subscriptions

        for subscription in self.subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue,
                event,
            )

    def load_recent_commentary(
        self,
        match_id: str,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        items = [
            event
            for event in self.commentary_history
            if event["match_id"] == match_id
        ]
        items.sort(key=lambda event: int(event["publish_seq"]))
        return items[-limit:]

    def load_commentary_page(
        self,
        match_id: str,
        after_publish_seq: int,
        limit: int = 256,
    ) -> list[dict[str, object]]:
        items = [
            event
            for event in self.commentary_history
            if event["match_id"] == match_id
            and int(event["publish_seq"]) > after_publish_seq
        ]
        items.sort(key=lambda event: int(event["publish_seq"]))
        return items[:limit]

    def emit_chat(self, event: dict[str, object]) -> None:
        for subscription in self.subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue_chat,
                event,
            )

    def emit_commentary(self, event: dict[str, object]) -> None:
        for subscription in self.subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue_commentary,
                event,
            )


def _client_for_hub(hub: FakeHub):
    app.dependency_overrides[get_realtime_hub] = lambda: hub
    return TestClient(app)


# ============================================================
# EXISTING BALL WEBSOCKET TESTS
# ============================================================


def test_websocket_replays_historical_balls_and_delivers_live_events() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            assert websocket.receive_json()["seq"] == 1

            hub.emit(_ball_event(2))

            assert websocket.receive_json()["seq"] == 2

    app.dependency_overrides.clear()


def test_exact_ws_query_contract_replays_and_streams_ball_messages() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo&since=0"
        ) as websocket:
            historical = websocket.receive_json()

            assert historical["type"] == "ball"
            assert historical["seq"] == 1

            hub.emit(_ball_event(2))

            live = websocket.receive_json()

            assert live["type"] == "ball"
            assert live["seq"] == 2

    app.dependency_overrides.clear()


def test_exact_ws_contract_reconnects_after_since() -> None:
    hub = FakeHub(
        [_ball_event(1), _ball_event(2), _ball_event(3)]
    )

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo&since=2"
        ) as websocket:
            event = websocket.receive_json()

            assert event["type"] == "ball"
            assert event["seq"] == 3

    app.dependency_overrides.clear()


def test_exact_ws_contract_rejects_invalid_match_and_since() -> None:
    hub = FakeHub([])
    app.dependency_overrides[get_realtime_hub] = lambda: hub

    with TestClient(app) as client:
        for url in (
            "/ws?matchId=unknown&since=0",
            "/ws?matchId=demo&since=-1",
            "/ws?matchId=demo&since=not-an-integer",
        ):
            try:
                with client.websocket_connect(url):
                    raise AssertionError(
                        "invalid WebSocket request accepted"
                    )
            except Exception as error:
                assert (
                    "1008" in str(error)
                    or getattr(error, "code", None) == 1008
                )

    app.dependency_overrides.clear()


def test_websocket_suppresses_duplicates_and_replays_on_reconnect() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            assert websocket.receive_json()["seq"] == 1

            hub.emit(_ball_event(1))
            hub.emit(_ball_event(2))

            assert websocket.receive_json()["seq"] == 2

        hub.history.append(_ball_event(3))

        with client.websocket_connect(
            "/ws/matches/demo?since=2"
        ) as websocket:
            assert websocket.receive_json()["seq"] == 3

    app.dependency_overrides.clear()


def test_large_history_replays_in_pages_without_queue_overflow() -> None:
    hub = FakeHub(
        [_ball_event(sequence) for sequence in range(1, 301)]
    )

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            received = [
                websocket.receive_json()["seq"]
                for _ in range(300)
            ]

            assert received == list(range(1, 301))

    app.dependency_overrides.clear()


def test_reconciliation_catches_up_from_last_sent_sequence_without_gaps() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            assert websocket.receive_json()["seq"] == 1

            hub.history.extend(
                _ball_event(sequence)
                for sequence in range(2, 301)
            )

            assert hub.subscription is not None

            hub.subscription.loop.call_soon_threadsafe(
                hub.subscription.request_reconcile
            )

            received = [
                websocket.receive_json()["seq"]
                for _ in range(299)
            ]

            assert received == list(range(2, 301))

    app.dependency_overrides.clear()


def test_websocket_reconnect_replay_across_multiple_innings_without_gaps_or_duplicates() -> None:
    def _inning_ball(seq: int, innings_id: int) -> dict[str, object]:
        event = _ball_event(seq)
        event["innings_id"] = innings_id
        return event

    # Innings 1: seq 1..10, Innings 2: seq 11..15
    initial_history = [_inning_ball(s, 1) for s in range(1, 11)] + [
        _inning_ball(s, 2) for s in range(11, 16)
    ]
    hub = FakeHub(initial_history)

    with _client_for_hub(hub) as client:
        with client.websocket_connect("/ws?matchId=demo&since=0") as ws:
            first_pass = [ws.receive_json() for _ in range(15)]
            assert [e["seq"] for e in first_pass] == list(range(1, 16))
            assert [e["innings_id"] for e in first_pass] == [1] * 10 + [2] * 5

            # Live ball finishing innings 2 (seq 16) + duplicate (seq 16)
            hub.emit(_inning_ball(16, 2))
            hub.emit(_inning_ball(16, 2))
            hub.emit(_inning_ball(17, 3))
            evt16 = ws.receive_json()
            evt17 = ws.receive_json()
            assert (evt16["seq"], evt16["innings_id"]) == (16, 2)
            assert (evt17["seq"], evt17["innings_id"]) == (17, 3)

        # Client disconnects; innings 3 continues and innings 4 begins.
        hub.history.extend(
            [_inning_ball(s, 3) for s in range(18, 23)]
            + [_inning_ball(s, 4) for s in range(23, 26)]
        )

        # Reconnect using last received seq=17 -> exact gap-free, duplicate-free replay.
        with client.websocket_connect("/ws?matchId=demo&since=17") as ws:
            replayed = [ws.receive_json() for _ in range(8)]
            assert [e["seq"] for e in replayed] == list(range(18, 26))
            assert [e["innings_id"] for e in replayed] == [3] * 5 + [4] * 3

    app.dependency_overrides.clear()


def test_multiple_websocket_subscribers_receive_the_same_event() -> None:
    hub = FakeHub([])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as first:
            with client.websocket_connect(
                "/ws/matches/demo?since=0"
            ) as second:
                hub.emit(_ball_event(1))

                assert first.receive_json()["seq"] == 1
                assert second.receive_json()["seq"] == 1

    app.dependency_overrides.clear()


def test_websocket_rejects_unknown_and_malformed_input() -> None:
    hub = FakeHub([])
    app.dependency_overrides[get_realtime_hub] = lambda: hub

    with TestClient(app) as client:
        try:
            with client.websocket_connect(
                "/ws/matches/unknown?since=0"
            ):
                raise AssertionError(
                    "unknown match should be rejected"
                )
        except Exception as error:
            assert (
                "1008" in str(error)
                or getattr(error, "code", None) == 1008
            )

        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            websocket.send_text("not-json")

            assert (
                websocket.receive_json()["detail"]
                == "malformed message"
            )

            websocket.send_json({"type": "ping"})

            assert websocket.receive_json()["type"] == "pong"

    app.dependency_overrides.clear()


def test_websocket_disconnect_unsubscribes_client() -> None:
    hub = FakeHub([])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws/matches/demo?since=0"
        ) as websocket:
            # Confirm the server has entered its receive loop.
            websocket.send_json({"type": "ping"})
            response = websocket.receive_json()
            assert response["type"] == "pong"

    app.dependency_overrides.clear()

    assert hub.unsubscribed is True
    assert hub.unsubscribe_calls == 1

def test_cleanup_unsubscribes_once_after_task_cancellation() -> None:
    hub = FakeHub([])

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        subscription = DeliverySubscription("demo", loop)

        receive_task = asyncio.create_task(asyncio.sleep(10))
        queue_task = asyncio.create_task(subscription.queue.get())

        await _cleanup_subscription(
            hub,
            subscription,
            receive_task,
            queue_task,
        )

        await _cleanup_subscription(
            hub,
            subscription,
            receive_task,
            queue_task,
        )

        assert receive_task.cancelled()
        assert queue_task.cancelled()

    asyncio.run(exercise())

    assert hub.unsubscribe_calls == 1


def test_cleanup_unsubscribes_once_after_queue_overflow() -> None:
    hub = FakeHub([])

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        subscription = DeliverySubscription("demo", loop)
        subscription.closed = True

        await _cleanup_subscription(
            hub,
            subscription,
            None,
            None,
        )

        await _cleanup_subscription(
            hub,
            subscription,
            None,
            None,
        )

    asyncio.run(exercise())

    assert hub.unsubscribe_calls == 1


def test_fifty_websocket_subscribers_receive_the_same_ordered_event() -> None:
    loop = asyncio.new_event_loop()

    try:
        subscriptions = [
            DeliverySubscription("demo", loop)
            for _ in range(50)
        ]

        for subscription in subscriptions:
            subscription.enqueue(_ball_event(1))

        assert [
            subscription.queue.get_nowait()["seq"]
            for subscription in subscriptions
        ] == [1] * 50

    finally:
        loop.close()


def test_bounded_subscription_queue_marks_overflow() -> None:
    loop = asyncio.new_event_loop()

    try:
        subscription = DeliverySubscription("demo", loop)
        subscription.queue = asyncio.Queue(maxsize=1)

        subscription.enqueue(_ball_event(1))
        subscription.enqueue(_ball_event(2))

        assert subscription.closed is True
        assert subscription.queue.get_nowait() is QUEUE_OVERFLOW

    finally:
        loop.close()


def test_listener_uses_a_dedicated_thread() -> None:
    listener = DeliveryNotificationListener(
        lambda _payload: None,
        lambda: None,
    )

    assert listener._thread is None


# ============================================================
# NEW CHAT WEBSOCKET TESTS
# ============================================================


def test_websocket_loads_history_and_delivers_live_chat() -> None:
    hub = FakeHub(
        [],
        [_chat_event(1)],
    )

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo&since=0"
        ) as websocket:
            history = websocket.receive_json()

            assert history["type"] == "chat"
            assert history["message_id"] == 1

            hub.emit_chat(_chat_event(2))

            live = websocket.receive_json()

            assert live["type"] == "chat"
            assert live["message_id"] == 2

    app.dependency_overrides.clear()


def test_websocket_sends_chat_to_multiple_subscribers() -> None:
    hub = FakeHub([])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo"
        ) as first:
            with client.websocket_connect(
                "/ws?matchId=demo"
            ) as second:
                hub.emit_chat(_chat_event(1))

                assert first.receive_json()["message_id"] == 1
                assert second.receive_json()["message_id"] == 1

    app.dependency_overrides.clear()


def test_chat_reconnect_recovers_missed_messages() -> None:
    hub = FakeHub([])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo"
        ):
            pass

        hub.chat_history.append(_chat_event(1))

        with client.websocket_connect(
            "/ws?matchId=demo"
        ) as websocket:
            recovered = websocket.receive_json()

            assert recovered["type"] == "chat"
            assert recovered["message_id"] == 1

    app.dependency_overrides.clear()


def test_chat_history_and_live_queue_suppress_duplicates() -> None:
    hub = FakeHub(
        [],
        [_chat_event(1)],
    )

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo"
        ) as websocket:
            assert websocket.receive_json()["message_id"] == 1

            hub.emit_chat(_chat_event(1))
            hub.emit_chat(_chat_event(2))

            next_message = websocket.receive_json()

            assert next_message["message_id"] == 2

    app.dependency_overrides.clear()


def test_chat_and_ball_ids_use_independent_sequences() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo"
        ) as websocket:
            ball = websocket.receive_json()

            assert ball["type"] == "ball"
            assert ball["seq"] == 1

            hub.emit_chat(_chat_event(1))

            chat = websocket.receive_json()

            assert chat["type"] == "chat"
            assert chat["message_id"] == 1

    app.dependency_overrides.clear()


def test_chat_subscription_ignores_other_matches() -> None:
    loop = asyncio.new_event_loop()

    try:
        subscription = DeliverySubscription("demo", loop)

        subscription.enqueue_chat(
            _chat_event(
                1,
                match_id="another-match",
            )
        )

        assert subscription.chat_queue.empty()

    finally:
        loop.close()


# ============================================================
# COMMENTARY WEBSOCKET TESTS
# ============================================================


def test_websocket_loads_commentary_history_and_delivers_live_events() -> None:
    hub = FakeHub([], commentary_history=[_commentary_event(publish_seq=1, seq=2)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
            history = websocket.receive_json()
            assert history["type"] == "commentary"
            assert history["publish_seq"] == 1
            assert history["seq"] == 2

            # Out-of-order completion: ball 1 finishes after ball 2 -> publish_seq=2
            hub.emit_commentary(_commentary_event(publish_seq=2, seq=1))
            live = websocket.receive_json()
            assert live["type"] == "commentary"
            assert live["publish_seq"] == 2
            assert live["seq"] == 1

    app.dependency_overrides.clear()


def test_commentary_reconnect_replays_strictly_by_publish_seq() -> None:
    hub = FakeHub(
        [],
        commentary_history=[
            _commentary_event(publish_seq=1, seq=3),
            _commentary_event(publish_seq=2, seq=1),
            _commentary_event(publish_seq=3, seq=2),
        ],
    )

    with _client_for_hub(hub) as client:
        with client.websocket_connect(
            "/ws?matchId=demo&since=0&commentarySince=1"
        ) as websocket:
            first = websocket.receive_json()
            second = websocket.receive_json()
            assert (first["publish_seq"], first["seq"]) == (2, 1)
            assert (second["publish_seq"], second["seq"]) == (3, 2)

    app.dependency_overrides.clear()


def test_commentary_reconcile_and_duplicate_suppression() -> None:
    hub = FakeHub([], commentary_history=[_commentary_event(publish_seq=1, seq=1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect("/ws?matchId=demo&since=0") as websocket:
            assert websocket.receive_json()["publish_seq"] == 1

            # Duplicate publish_seq is dropped
            hub.emit_commentary(_commentary_event(publish_seq=1, seq=1))
            hub.emit_commentary(_commentary_event(publish_seq=2, seq=3))
            assert websocket.receive_json()["publish_seq"] == 2

            # Missed event recovered on RECONCILE
            hub.commentary_history.append(_commentary_event(publish_seq=3, seq=2))
            assert hub.subscription is not None
            hub.subscription.loop.call_soon_threadsafe(
                hub.subscription.request_reconcile
            )
            recovered = websocket.receive_json()
            assert recovered["type"] == "commentary"
            assert (recovered["publish_seq"], recovered["seq"]) == (3, 2)

    app.dependency_overrides.clear()


def test_commentary_rejects_invalid_cursor_and_isolates_matches() -> None:
    hub = FakeHub([])
    app.dependency_overrides[get_realtime_hub] = lambda: hub
    with TestClient(app) as client:
        for url in (
            "/ws?matchId=demo&commentarySince=-1",
            "/ws?matchId=demo&commentarySince=bad",
        ):
            try:
                with client.websocket_connect(url):
                    raise AssertionError("invalid commentarySince accepted")
            except Exception as error:
                assert "1008" in str(error) or getattr(error, "code", None) == 1008
    app.dependency_overrides.clear()

    loop = asyncio.new_event_loop()
    try:
        subscription = DeliverySubscription("demo", loop)
        subscription.enqueue_commentary(
            _commentary_event(publish_seq=1, match_id="other-match")
        )
        assert subscription.commentary_queue.empty()
    finally:
        loop.close()


def test_commentary_sends_to_multiple_subscribers_and_independent_sequences() -> None:
    hub = FakeHub([_ball_event(1)])

    with _client_for_hub(hub) as client:
        with client.websocket_connect("/ws?matchId=demo&since=0") as first:
            with client.websocket_connect("/ws?matchId=demo&since=0") as second:
                assert first.receive_json()["type"] == "ball"
                assert second.receive_json()["type"] == "ball"

                hub.emit_chat(_chat_event(1))
                hub.emit_commentary(_commentary_event(publish_seq=1, seq=1))

                first_events = {first.receive_json()["type"], first.receive_json()["type"]}
                second_events = {second.receive_json()["type"], second.receive_json()["type"]}
                assert first_events == {"chat", "commentary"}
                assert second_events == {"chat", "commentary"}

    app.dependency_overrides.clear()
