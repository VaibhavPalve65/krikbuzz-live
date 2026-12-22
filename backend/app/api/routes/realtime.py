from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, WebSocket
from sqlalchemy.exc import SQLAlchemyError
from starlette.websockets import WebSocketDisconnect

from app.realtime.hub import (
    HISTORY_PAGE_SIZE,
    RECONCILE,
    QUEUE_OVERFLOW,
    DeliveryHub,
    DeliverySubscription,
    get_realtime_hub,
)


router = APIRouter()
HEARTBEAT_SECONDS = 20.0


def _parse_since(websocket: WebSocket) -> int | None:
    raw_since = websocket.query_params.get("since", "0")
    try:
        since = int(raw_since)
    except (TypeError, ValueError):
        return None
    return since if since >= 0 else None


async def _send_ordered(
    websocket: WebSocket,
    hub: DeliveryHub,
    match_id: str,
    subscription: DeliverySubscription,
    event: dict[str, object],
    cursor: int,
) -> int:
    sequence = int(event["seq"])
    if sequence <= cursor:
        return cursor
    if sequence > cursor + 1:
        cursor = await _replay_history(
            websocket, hub, match_id, subscription, cursor
        )
    if sequence > cursor:
        await _send_ball(websocket, event)
        cursor = sequence
        subscription.mark_sent(sequence)
    return cursor


async def _replay_history(
    websocket: WebSocket,
    hub: DeliveryHub,
    match_id: str,
    subscription: DeliverySubscription,
    cursor: int,
) -> int:
    while True:
        page = await asyncio.to_thread(
            hub.load_ball_page, match_id, cursor
        )
        for historic_event in page:
            historic_sequence = int(historic_event["seq"])
            if historic_sequence > cursor:
                await _send_ball(websocket, historic_event)
                cursor = historic_sequence
                subscription.mark_sent(cursor)
        if len(page) < HISTORY_PAGE_SIZE:
            return cursor


async def _cleanup_subscription(
    hub: DeliveryHub,
    subscription: DeliverySubscription,
    receive_task: asyncio.Task[object] | None,
    queue_task: asyncio.Task[object] | None,
) -> None:
    """Cancel pending tasks and unsubscribe exactly once."""
    if subscription.cleanup_complete:
        return
    subscription.cleanup_complete = True

    tasks = [task for task in (receive_task, queue_task) if task is not None]
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.to_thread(hub.unsubscribe, subscription)


async def _send_ball(
    websocket: WebSocket, event: dict[str, object]
) -> None:
    payload = dict(event)
    payload["type"] = "ball"
    await websocket.send_json(payload)


async def _serve_match_websocket(
    websocket: WebSocket,
    match_id: str,
    since: int,
    hub: DeliveryHub,
) -> None:
    try:
        exists = await asyncio.to_thread(hub.match_exists, match_id)
    except SQLAlchemyError:
        await websocket.close(code=1013, reason="database unavailable")
        return
    if not exists:
        await websocket.close(code=1008, reason="match not found")
        return

    await websocket.accept()
    subscription = hub.subscribe(match_id, since, asyncio.get_running_loop())
    receive_task: asyncio.Task[object] | None = asyncio.create_task(
        websocket.receive()
    )
    queue_task: asyncio.Task[object] | None = None
    cursor = since
    try:
        cursor = await _replay_history(
            websocket, hub, match_id, subscription, cursor
        )

        while True:
            queue_task = asyncio.create_task(subscription.queue.get())
            done, pending = await asyncio.wait(
                {queue_task, receive_task},
                timeout=HEARTBEAT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                if task is queue_task:
                    task.cancel()
            pending_queue_tasks = [
                task for task in pending if task is queue_task
            ]
            if pending_queue_tasks:
                await asyncio.gather(
                    *pending_queue_tasks, return_exceptions=True
                )

            if not done:
                await websocket.send_json(
                    {
                        "type": "heartbeat",
                        "match_id": match_id,
                        "seq": cursor,
                    }
                )
                continue

            if receive_task in done:
                message = receive_task.result()
                if message["type"] == "websocket.disconnect":
                    return
                if message["type"] == "websocket.receive":
                    raw_text = message.get("text")
                    if raw_text is not None:
                        try:
                            incoming = json.loads(raw_text)
                        except json.JSONDecodeError:
                            await websocket.send_json(
                                {
                                    "type": "error",
                                    "match_id": match_id,
                                    "seq": cursor,
                                    "detail": "malformed message",
                                }
                            )
                        else:
                            if (
                                isinstance(incoming, dict)
                                and incoming.get("type") == "ping"
                            ):
                                await websocket.send_json(
                                    {
                                        "type": "pong",
                                        "match_id": match_id,
                                        "seq": cursor,
                                    }
                                )
                            else:
                                await websocket.send_json(
                                    {
                                        "type": "error",
                                        "match_id": match_id,
                                        "seq": cursor,
                                        "detail": "unsupported message",
                                    }
                                )
                receive_task = asyncio.create_task(websocket.receive())

            if queue_task in done:
                event = queue_task.result()
                if event is QUEUE_OVERFLOW:
                    await websocket.close(
                        code=1013, reason="delivery queue overflow"
                    )
                    return
                if event is RECONCILE:
                    subscription.begin_reconcile()
                    cursor = await _replay_history(
                        websocket, hub, match_id, subscription, cursor
                    )
                    continue
                cursor = await _send_ordered(
                    websocket, hub, match_id, subscription, event, cursor
                )
    except WebSocketDisconnect:
        return
    finally:
        await _cleanup_subscription(
            hub, subscription, receive_task, queue_task
        )


@router.websocket("/ws")
async def match_websocket_query(
    websocket: WebSocket,
    hub: DeliveryHub = Depends(get_realtime_hub),
) -> None:
    match_id = websocket.query_params.get("matchId")
    since = _parse_since(websocket)
    if not match_id or since is None:
        await websocket.close(code=1008, reason="invalid matchId or since")
        return
    await _serve_match_websocket(websocket, match_id, since, hub)


@router.websocket("/ws/matches/{match_id}")
async def match_websocket_alias(
    websocket: WebSocket,
    match_id: str,
    hub: DeliveryHub = Depends(get_realtime_hub),
) -> None:
    since = _parse_since(websocket)
    if since is None:
        await websocket.close(code=1008, reason="since must be non-negative")
        return
    await _serve_match_websocket(websocket, match_id, since, hub)
