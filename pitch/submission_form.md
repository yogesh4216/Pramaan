# BUILD 2036 · hack2skill submission form — copy/paste text

## Challenges
Frontier 03 – Digital Infrastructure

## Prototype Brief
Pramaan is an intent firewall for AI-agent UPI payments. By 2036 AI agents will pay on our behalf, but UPI verifies the person (PIN, device), not the intent. Agents can be prompt-injected by a web page, pick look-alike payees, drift beyond what was asked, or loop and pay twice. Pramaan turns the user's instruction ("groceries from BigBasket, max ₹2,000, food only") into a signed mandate and checks every agent payment before it reaches UPI: L1 deterministic rules (caps, budget, expiry, duplicates, velocity, item scope), L2 payee trust (VPA reputation, look-alike/typosquat detection), L3 prompt-injection scan, with an LLM judge only for ambiguous cases. Each payment is allowed, sent to the user for UPI-PIN confirmation, or blocked, and every decision becomes a SHA-256 hash-chained, Ed25519-signed receipt that the PSP verifies before paying. Working prototype: REST API + dashboard, 6 live scenarios, 25 automated tests, ~0.5 ms median decision. UPI rail is simulated.

## What is the tech stack being used in your solution?
Backend: Python 3.12, FastAPI, Pydantic, Uvicorn. Security: Python cryptography library (Ed25519 signatures; SHA-256 hash-chained receipt ledger). Verification engine: L1 deterministic rule engine; L2 payee trust with Damerau-Levenshtein distance + Unicode homoglyph skeletons against a VPA registry; L3 regex/heuristic prompt-injection scanner with span highlighting, plus an optional LLM intent judge via the Anthropic API (Claude Haiku 5.5, structured JSON output) with an offline heuristic fallback; the LLM can only add friction, never approve. Frontend: plain HTML/CSS/JavaScript dashboard (no build step, works offline). Testing: pytest (25 tests incl. race-condition and auth tests). DevOps: Docker, docker-compose, Render Blueprint, Railway, one-command run.sh. Demo video: Playwright, edge-tts, ffmpeg. Prototype storage is in-memory; the UPI/PSP rail is simulated.

## GitHub Public Repository Link
https://github.com/yogesh4216/Pramaan

## Demo Video Link
https://github.com/yogesh4216/Pramaan/raw/master/demo/pramaan_demo.mp4
(Better: upload demo/pramaan_demo.mp4 to YouTube as Unlisted, or Google Drive with "Anyone with the link", and paste that link — it plays in the browser for every judge.)

## Deployed Link (if any)
Leave blank, or paste your Render URL after deploying (https://pramaan-xxxx.onrender.com).

## Upload your Solution Deck/PPT
pitch/Pramaan_BUILD2036_Pitch.pdf  (≤ 5 MB)
