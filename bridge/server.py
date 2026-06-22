"""
Bridge server: proxies audio between Twilio Media Streams and the OpenAI Realtime API.

Run with: python bridge/server.py
Requires ngrok running on port 5050: ngrok http 5050
"""

import os
import json
import base64
import asyncio
import websockets
from fastapi import FastAPI, WebSocket, Request
from fastapi.responses import JSONResponse
from twilio.twiml.voice_response import VoiceResponse, Connect, Stream
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
PORT = int(os.getenv("PORT", 5050))
OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview"

if not OPENAI_API_KEY:
    raise ValueError("Missing OPENAI_API_KEY in .env")

LOG_EVENT_TYPES = [
    "error",
    "response.done",
    "response.content.done",
    "input_audio_buffer.speech_started",
    "input_audio_buffer.speech_stopped",
    "input_audio_buffer.committed",
    "session.created",
    "session.updated",
    "rate_limits.updated",
]

# ---------------------------------------------------------------------------
# Shared state — set by run_calls.py before each outbound call
# ---------------------------------------------------------------------------
current_persona = {
    "system_message": "You are a friendly patient calling a doctor's office to schedule an appointment.",
    "voice": "alloy",
}

app = FastAPI()


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------
@app.get("/", response_class=JSONResponse)
async def index():
    return {"status": "running"}


@app.post("/set-persona")
async def set_persona(request: Request):
    """Called by run_calls.py to configure the persona before placing a call."""
    data = await request.json()
    current_persona["system_message"] = data["system_message"]
    current_persona["voice"] = data.get("voice", "alloy")
    return {"ok": True, "persona": data.get("name", "unknown")}


@app.api_route("/outbound-call-twiml", methods=["GET", "POST"])
async def outbound_call_twiml(request: Request):
    """
    Twilio hits this webhook when the outbound call connects.
    Returns TwiML that opens a bidirectional Media Stream back to our server.
    """
    from starlette.responses import Response

    twiml = VoiceResponse()
    twiml.pause(length=1)

    host = request.url.hostname
    connect = Connect()
    stream = Stream(url=f"wss://{host}/media-stream")
    connect.append(stream)
    twiml.append(connect)

    return Response(content=str(twiml), media_type="text/xml")


# ---------------------------------------------------------------------------
# WebSocket: Twilio <-> OpenAI Realtime proxy
# ---------------------------------------------------------------------------
@app.websocket("/media-stream")
async def media_stream(websocket: WebSocket):
    """Proxy audio between Twilio and OpenAI Realtime API."""
    await websocket.accept()
    print("[bridge] Twilio WebSocket connected")

    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "OpenAI-Beta": "realtime=v1",
    }

    async with websockets.connect(
        OPENAI_REALTIME_URL, additional_headers=headers
    ) as openai_ws:
        # State
        stream_sid = None
        latest_media_timestamp = 0
        last_assistant_item = None
        response_start_timestamp_twilio = None

        # ----- Send session config to OpenAI -----
        async def send_session_update():
            session_update = {
                "type": "session.update",
                "session": {
                    "turn_detection": {"type": "server_vad"},
                    "input_audio_format": "g711_ulaw",
                    "output_audio_format": "g711_ulaw",
                    "voice": current_persona["voice"],
                    "instructions": current_persona["system_message"],
                    "modalities": ["text", "audio"],
                    "temperature": 0.8,
                },
            }
            await openai_ws.send(json.dumps(session_update))
            print(f"[bridge] Session configured — voice={current_persona['voice']}")

        # ----- Have the AI speak first -----
        async def send_initial_greeting():
            greeting = {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "The phone is ringing and someone just picked up. "
                                "Greet them naturally as the patient you are. "
                                "Start the conversation by saying hello and stating why you're calling."
                            ),
                        }
                    ],
                },
            }
            await openai_ws.send(json.dumps(greeting))
            await openai_ws.send(json.dumps({"type": "response.create"}))
            print("[bridge] Initial greeting sent")

        await send_session_update()

        # ----- Receive from OpenAI, forward to Twilio -----
        async def openai_to_twilio():
            nonlocal last_assistant_item, response_start_timestamp_twilio
            try:
                async for raw in openai_ws:
                    event = json.loads(raw)
                    event_type = event.get("type", "")

                    if event_type in LOG_EVENT_TYPES:
                        print(f"[openai] {event_type}")

                    # Forward audio deltas to Twilio
                    if (
                        event_type == "response.audio.delta"
                        and "delta" in event
                        and stream_sid
                    ):
                        audio = event["delta"]
                        await websocket.send_json(
                            {
                                "event": "media",
                                "streamSid": stream_sid,
                                "media": {"payload": audio},
                            }
                        )
                        if response_start_timestamp_twilio is None:
                            response_start_timestamp_twilio = latest_media_timestamp

                    # Track the assistant item id for interruption truncation
                    if event_type == "response.output_item.added":
                        item = event.get("item", {})
                        if item.get("role") == "assistant":
                            last_assistant_item = item.get("id")

                    # Handle interruptions (barge-in)
                    if event_type == "input_audio_buffer.speech_started":
                        print("[bridge] Barge-in detected — clearing Twilio buffer")
                        if stream_sid:
                            await websocket.send_json(
                                {"event": "clear", "streamSid": stream_sid}
                            )
                        if last_assistant_item and response_start_timestamp_twilio is not None:
                            elapsed = latest_media_timestamp - response_start_timestamp_twilio
                            truncate = {
                                "type": "conversation.item.truncate",
                                "item_id": last_assistant_item,
                                "content_index": 0,
                                "audio_end_ms": max(0, elapsed),
                            }
                            await openai_ws.send(json.dumps(truncate))
                        response_start_timestamp_twilio = None

                    if event_type == "response.output_item.done":
                        response_start_timestamp_twilio = None

            except Exception as e:
                print(f"[openai] Error: {e}")

        # ----- Receive from Twilio, forward to OpenAI -----
        async def twilio_to_openai():
            nonlocal stream_sid, latest_media_timestamp
            try:
                async for raw in websocket.iter_text():
                    data = json.loads(raw)
                    event = data.get("event")

                    if event == "start":
                        stream_sid = data["start"]["streamSid"]
                        print(f"[twilio] Stream started: {stream_sid}")
                        # Send the initial greeting once the stream is live
                        await send_initial_greeting()

                    elif event == "media":
                        latest_media_timestamp = int(
                            data["media"].get("timestamp", 0)
                        )
                        audio_payload = data["media"]["payload"]
                        audio_append = {
                            "type": "input_audio_buffer.append",
                            "audio": audio_payload,
                        }
                        await openai_ws.send(json.dumps(audio_append))

                    elif event == "stop":
                        print("[twilio] Stream stopped")
                        break

            except Exception as e:
                print(f"[twilio] Error: {e}")

        # Run both directions concurrently
        await asyncio.gather(openai_to_twilio(), twilio_to_openai())

    print("[bridge] Connection closed")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    print(f"[bridge] Starting server on port {PORT}")
    print(f"[bridge] Make sure ngrok is running: ngrok http {PORT}")
    uvicorn.run(app, host="0.0.0.0", port=PORT)