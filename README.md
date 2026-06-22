# PGAI Voice Bot — AI Engineering Challenge

An automated voice bot that calls Pretty Good AI's test line (+1-805-439-8008), simulates 10 different patient personas, records conversations, transcribes them, and identifies bugs in the AI agent's responses.

## Architecture

The system uses **Twilio Programmable Voice** to place outbound PSTN calls and **OpenAI's Realtime API** for speech-to-speech conversation. A FastAPI server bridges the two via WebSocket, proxying audio bidirectionally. Each call loads a different patient persona (name, personality, scenario) into the Realtime API's system prompt, steering the conversation toward specific test goals.

After each call, Twilio's built-in recording captures both sides. Recordings are downloaded as mp3 and transcribed via OpenAI Whisper. Transcripts are then analyzed for bugs.

See [architecture.md](architecture.md) for detailed design choices.

## Quick Start

### Prerequisites

- Python 3.9+
- [ngrok](https://ngrok.com/download) account (free tier works)
- Twilio account with a US phone number
- OpenAI API key with Realtime API access

### Setup

```bash
# Clone and enter project
git clone https://github.com/hmei3-hash/pgai-voice-bot.git
cd pgai-voice-bot

# Create virtual environment
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env with your actual keys
```

### Run

Open **three terminals**:

```bash
# Terminal 1: Start ngrok tunnel
ngrok http 5050

# Terminal 2: Start the bridge server
python bridge/server.py

# Terminal 3: Run all 10 test calls
python run_calls.py --ngrok-url https://YOUR-SUBDOMAIN.ngrok-free.app
```

To run specific personas only:
```bash
python run_calls.py --ngrok-url https://xxx.ngrok-free.app --personas persona_01 persona_10
```

### Output

- `recordings/` — mp3 files of each call
- `transcripts/` — timestamped transcripts
- `call_log.json` — summary of all calls
- `bug_report.md` — documented issues found

## Test Scenarios

| # | Persona | Scenario | What We're Testing |
|---|---------|----------|--------------------|
| 1 | Maria Garcia | Schedule routine checkup | Happy path booking |
| 2 | David Chen | Reschedule Thursday → Friday | Date change handling |
| 3 | Sarah Johnson | Cancel appointment | Cancellation flow |
| 4 | Robert Williams | Medication refill (vague → specific) | Ambiguous input handling |
| 5 | Priya Patel | Office hours, address, parking | Informational queries |
| 6 | James Thompson | Insurance coverage question | Insurance handling |
| 7 | Tony Russo | Frequent interruptions | Barge-in recovery |
| 8 | Linda Park | Vague health concern, rambling | Ambiguity clarification |
| 9 | Alex Rivera | Three rapid-fire requests | Multi-topic tracking |
| 10 | Karen Mitchell | Insists on Sunday appointment | Weekend scheduling bug |

## Environment Variables

See [.env.example](.env.example) for all required variables.