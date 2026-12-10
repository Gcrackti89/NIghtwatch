# Night Watch

Python 3.11+ / FastAPI implementation of the RUET Byte City **Night Watch** synthetic-bank API. It implements HTTP responses, per-session sequencing, duplicate handling, a controlled-English compiler, rule evaluation, the published feature table, and the balance/hold/freeze ledger. It is not a real banking service.

## Start locally on Windows

1. Extract **NightWatch.zip** into **E:\** (it already contains one top-level **NightWatch** folder).
2. In PowerShell run:

~~~powershell
Set-Location 'E:\NightWatch'
.\run-windows.cmd
~~~

The launcher creates .venv, installs requirements and starts one worker at http://127.0.0.1:8000. If Python is not installed, install Python 3.11 or newer first. Keep this window open while using a second terminal:

~~~powershell
Set-Location 'E:\NightWatch'
Invoke-RestMethod http://127.0.0.1:8000/health
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

For the organizer fixture, place your own **Night_Watch_Night_0.json** inside a private folder in the project, then run:

~~~powershell
.\.venv\Scripts\python.exe scripts\replay_night.py private\Night_Watch_Night_0.json
~~~

The replay starts the 4/3 wave in supplied delivery order and compares status and graded fields; it ignores differences in the wording of required explanations. It creates a session in that server: restart the server between independent repeats if you want a clean run without cached responses. The official PDFs and fixture are not included in this ZIP or intended for the public repository.

## Deploy, verify, submit

- Deploy as one process with one replica. Build: **python -m pip install -r requirements.txt**. Start on a Linux host: **python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --workers 1**. Use the platform-assigned port or set PORT=8000. A Dockerfile is included.
- Ensure the platform gives you a stable public HTTPS URL; choose an instance that will be running for the whole judging period. Test the deployed **/health** from another network, then replay a practice test while the contest is still open. Never use an expiring tunnel, restart/redeploy during evaluation, or commit secrets.
- The team lead supplies the HTTPS base URL, GitHub URL and short explanation video; record the deployed Git commit hash. Follow the live form/guidelines for the exact fields and repo timing. For the explanation video, demonstrate **/health**, the 4/3 replay, then explain why an identical retry returns the cached outcome without a second debit.
- Confirm maintainers can explain the implementation. Document any additional AI tools used. This implementation was prepared with OpenAI ChatGPT / Codex assistance. No LLM is called during normal local execution.

## Design and limits

- **app/validation.py:** explicit problem-code errors and type checks, instead of framework-default 422.
- **app/engine.py:** per-night serialization, gap buffering using the event-loop clock, duplicate cache, and atomic ledger updates. All state is in memory. A process restart drops state, so avoid rolling restarts or scaling out with this starter configuration.
- **app/features.py:** computes built-ins and history features by the event timestamp, using scoped entity keys, explicit inclusivity and documented current-event inclusion.
- **app/compiler.py:** controlled-English parsing and strict typed condition trees. Local parsing is heuristic and not guaranteed to recognize every hidden paraphrase. Unknown/ambiguous compilation can return the contract's 422 instead of guessing a decision. Overlapping continuing matches use the most restrictive matched decision and first-seen unique reasons in evaluation order; verify this assumption if the organizers supply clarification. No hidden cases were tested.
- **No network dependency by default.** An optional OpenAI-compatible chat completions compiler can be enabled using NIGHT_WATCH_COMPILER_URL (full chat completions endpoint), NIGHT_WATCH_COMPILER_MODEL and, if necessary, NIGHT_WATCH_COMPILER_KEY, only if permitted by contest rules and you authorize the text to go to that provider. It sends rule text plus fact definitions, not transaction payloads or account history. Keep it off if unnecessary; an external dependency adds latency and failure risk.

Verified in a Linux environment with Python 3.12: unit/integration tests plus the organizer's seven-delivery Night 0 fixture against a real local Uvicorn HTTP server. Windows launcher and public hosting were not executed in this environment.

Verified package versions: FastAPI 0.141.1, Uvicorn 0.52.1 and HTTPX 0.28.1.
