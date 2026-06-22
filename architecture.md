# Architecture

## How It Works

The system places outbound PSTN calls through Twilio Programmable Voice to Pretty Good AI's test number. When the call connects, Twilio opens a bidirectional WebSocket media stream (8kHz μ-law audio) back to our FastAPI bridge server. The bridge server proxies this audio stream directly to OpenAI's Realtime API, which handles speech recognition, dialogue generation, text-to-speech, and voice activity detection in a single streaming WebSocket connection. Each call is preconfigured with a unique patient persona — name, personality, speaking style, and test scenario — injected as the system prompt before the call begins. After each call, Twilio's dual-channel recording is downloaded as mp3 and transcribed via OpenAI Whisper for analysis.

## Key Design Choices

**Speech-to-speech over cascaded STT→LLM→TTS:** The challenge's #1 evaluation criterion is voice conversation quality — submissions are rejected if the voice interaction isn't lucid. OpenAI's Realtime API collapses the entire speech pipeline into one hop, giving us native turn detection, barge-in handling, and sub-second latency without having to engineer our own VAD or turn-taking logic. A cascaded approach (Deepgram + ChatGPT + ElevenLabs) gives more control but requires building reliable turn management — exactly where awkward pauses come from — and we couldn't afford that risk in a 6-12 hour build window.

**Whisper for post-call transcription only:** Whisper is a batch transcriber with high accuracy but non-trivial latency. It belongs in the post-call pipeline producing the transcript deliverables, not in the live conversation loop where it would add unacceptable delay. The live STT is handled inside the Realtime API's streaming model.

**Twilio dual-channel recording:** Recording both sides on separate channels makes speaker attribution in transcripts trivial and produces the clean audio the challenge requires, without any additional recording infrastructure.