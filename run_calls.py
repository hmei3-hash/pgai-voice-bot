"""
Orchestrator: loops through personas, places outbound calls via Twilio,
downloads recordings, and transcribes with Whisper.

Usage:
  1. Start ngrok:           ngrok http 5050
  2. Start bridge server:   python bridge/server.py
  3. Run calls:             python run_calls.py --ngrok-url https://xxxx.ngrok-free.app
"""

import os
import sys
import json
import time
import argparse
import requests
from pathlib import Path
from dotenv import load_dotenv
from twilio.rest import Client

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER")
TARGET_PHONE_NUMBER = os.getenv("TARGET_PHONE_NUMBER", "+18054398008")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
BRIDGE_URL = os.getenv("BRIDGE_URL", "http://localhost:5050")

PERSONAS_FILE = Path("personas/personas.json")
RECORDINGS_DIR = Path("recordings")
TRANSCRIPTS_DIR = Path("transcripts")

RECORDINGS_DIR.mkdir(exist_ok=True)
TRANSCRIPTS_DIR.mkdir(exist_ok=True)

# Validate env
for var_name, var_val in [
    ("TWILIO_ACCOUNT_SID", TWILIO_ACCOUNT_SID),
    ("TWILIO_AUTH_TOKEN", TWILIO_AUTH_TOKEN),
    ("TWILIO_PHONE_NUMBER", TWILIO_PHONE_NUMBER),
    ("OPENAI_API_KEY", OPENAI_API_KEY),
]:
    if not var_val:
        print(f"ERROR: {var_name} not set in .env")
        sys.exit(1)

twilio_client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_personas():
    with open(PERSONAS_FILE) as f:
        return json.load(f)


def set_persona_on_server(persona: dict):
    """Tell the bridge server which persona to use for the next call."""
    resp = requests.post(f"{BRIDGE_URL}/set-persona", json=persona)
    resp.raise_for_status()
    print(f"  Persona set: {persona['name']}")


def place_call(ngrok_url: str) -> str:
    """Place an outbound call via Twilio and return the Call SID."""
    twiml_url = f"{ngrok_url}/outbound-call-twiml"
    call = twilio_client.calls.create(
        to=TARGET_PHONE_NUMBER,
        from_=TWILIO_PHONE_NUMBER,
        url=twiml_url,
        record=True,
        recording_channels="dual",
        recording_status_callback=f"{ngrok_url}/recording-status",
        recording_status_callback_event="completed",
    )
    print(f"  Call SID: {call.sid}")
    return call.sid


def wait_for_call_complete(call_sid: str, timeout: int = 300):
    """Poll Twilio until the call ends."""
    print("  Waiting for call to complete...", end="", flush=True)
    start = time.time()
    while time.time() - start < timeout:
        call = twilio_client.calls(call_sid).fetch()
        status = call.status
        if status in ("completed", "failed", "busy", "no-answer", "canceled"):
            print(f" {status}")
            return status
        print(".", end="", flush=True)
        time.sleep(5)
    print(" TIMEOUT")
    return "timeout"


def download_recordings(call_sid: str, persona_id: str):
    """Download call recordings as mp3."""
    print("  Fetching recordings...")
    time.sleep(10)  # Twilio needs a moment to process recordings

    recordings = twilio_client.recordings.list(call_sid=call_sid)
    if not recordings:
        # Retry once after more time
        print("  No recordings yet, retrying in 30s...")
        time.sleep(30)
        recordings = twilio_client.recordings.list(call_sid=call_sid)

    paths = []
    for i, rec in enumerate(recordings):
        # Download mp3 format
        mp3_url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Recordings/{rec.sid}.mp3"
        resp = requests.get(mp3_url, auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN))
        if resp.status_code == 200:
            filename = RECORDINGS_DIR / f"{persona_id}_call_{i+1}.mp3"
            filename.write_bytes(resp.content)
            print(f"  Saved: {filename}")
            paths.append(filename)
        else:
            print(f"  WARNING: Failed to download recording {rec.sid}: {resp.status_code}")
    return paths


def transcribe_recording(audio_path: Path, persona_id: str):
    """Transcribe an audio file using OpenAI Whisper API."""
    print(f"  Transcribing {audio_path.name}...")
    url = "https://api.openai.com/v1/audio/transcriptions"
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}

    with open(audio_path, "rb") as f:
        resp = requests.post(
            url,
            headers=headers,
            files={"file": (audio_path.name, f, "audio/mpeg")},
            data={
                "model": "whisper-1",
                "response_format": "verbose_json",
                "timestamp_granularities[]": "segment",
            },
        )

    if resp.status_code != 200:
        print(f"  WARNING: Whisper API error: {resp.status_code} - {resp.text}")
        return None

    result = resp.json()
    transcript_path = TRANSCRIPTS_DIR / f"{persona_id}_transcript.txt"

    # Format the transcript
    lines = []
    lines.append(f"Transcript for: {persona_id}")
    lines.append(f"Audio file: {audio_path.name}")
    lines.append(f"Duration: {result.get('duration', 'unknown')}s")
    lines.append("=" * 60)
    lines.append("")

    # Whisper doesn't separate speakers on dual-channel by default,
    # but we get timestamped segments
    for seg in result.get("segments", []):
        start = seg.get("start", 0)
        end = seg.get("end", 0)
        text = seg.get("text", "").strip()
        mins = int(start // 60)
        secs = start % 60
        lines.append(f"[{mins}:{secs:05.2f}] {text}")

    lines.append("")
    lines.append("--- END OF TRANSCRIPT ---")

    transcript_path.write_text("\n".join(lines))
    print(f"  Saved: {transcript_path}")
    return transcript_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Run PGAI voice bot test calls")
    parser.add_argument(
        "--ngrok-url",
        required=True,
        help="Your ngrok forwarding URL, e.g. https://xxxx.ngrok-free.app",
    )
    parser.add_argument(
        "--personas",
        nargs="*",
        help="Specific persona IDs to run (e.g. persona_01 persona_05). Runs all if omitted.",
    )
    parser.add_argument(
        "--delay",
        type=int,
        default=15,
        help="Seconds to wait between calls (default: 15)",
    )
    parser.add_argument(
        "--skip-transcribe",
        action="store_true",
        help="Skip Whisper transcription (just place calls and download recordings)",
    )
    args = parser.parse_args()

    ngrok_url = args.ngrok_url.rstrip("/")

    # Verify server is running
    try:
        r = requests.get(f"{BRIDGE_URL}/")
        if r.status_code != 200:
            raise Exception()
    except Exception:
        print("ERROR: Bridge server not running. Start it first:")
        print("  python bridge/server.py")
        sys.exit(1)

    personas = load_personas()

    # Filter if specific personas requested
    if args.personas:
        personas = [p for p in personas if p["id"] in args.personas]
        if not personas:
            print("ERROR: No matching personas found")
            sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  PGAI Voice Bot — {len(personas)} calls queued")
    print(f"  Target: {TARGET_PHONE_NUMBER}")
    print(f"  From:   {TWILIO_PHONE_NUMBER}")
    print(f"  Server: {ngrok_url}")
    print(f"{'='*60}\n")

    results = []

    for i, persona in enumerate(personas):
        print(f"\n--- Call {i+1}/{len(personas)}: {persona['name']} ({persona['id']}) ---")

        # 1. Set persona on bridge server
        set_persona_on_server(persona)
        time.sleep(2)

        # 2. Place the call
        call_sid = place_call(ngrok_url)

        # 3. Wait for it to finish
        status = wait_for_call_complete(call_sid)

        # 4. Download recording
        recording_paths = []
        if status == "completed":
            recording_paths = download_recordings(call_sid, persona["id"])

        # 5. Transcribe
        transcript_paths = []
        if recording_paths and not args.skip_transcribe:
            for rp in recording_paths:
                tp = transcribe_recording(rp, persona["id"])
                if tp:
                    transcript_paths.append(tp)

        results.append(
            {
                "persona": persona["name"],
                "persona_id": persona["id"],
                "call_sid": call_sid,
                "status": status,
                "recordings": [str(p) for p in recording_paths],
                "transcripts": [str(p) for p in transcript_paths],
            }
        )

        # Wait between calls to avoid rate limits
        if i < len(personas) - 1:
            print(f"\n  Waiting {args.delay}s before next call...")
            time.sleep(args.delay)

    # Summary
    print(f"\n\n{'='*60}")
    print("  RUN COMPLETE")
    print(f"{'='*60}")
    for r in results:
        status_icon = "✓" if r["status"] == "completed" else "✗"
        print(f"  {status_icon} {r['persona']:20s} — {r['status']:12s} — {len(r['recordings'])} recordings")

    # Save results log
    log_path = Path("call_log.json")
    with open(log_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nCall log saved to: {log_path}")


if __name__ == "__main__":
    main()
