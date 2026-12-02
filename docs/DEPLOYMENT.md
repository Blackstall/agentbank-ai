# Deployment

## Docker

The [Dockerfile](../Dockerfile) has two stages:
1. A Node stage builds the React UI.
2. A Python 3.12-slim stage installs the pinned requirements, generates the synthetic banks at build
   time, and runs Uvicorn as a non-root user on `$PORT` (default 8000).

A health check calls `/api/health`.

```bash
docker build -t agentbank-ai .
docker run -p 8000:8000 agentbank-ai
```

Run state (runs, events, audit log, checkpoints) lives in `AGENTBANK_STATE_DIR` (set to
`/tmp/agentbank-state` in the image). Mount a volume and point the variable at it to keep state across
restarts.

## Docker Compose with a local LLM

```bash
docker compose --profile llm up --build
docker compose exec ollama ollama pull llama3.2:3b
```

Without the `llm` profile, only the app starts and uses the template writer.

## Render (free tier)

1. Push the repository to GitHub.
2. In Render: **New → Blueprint**, then select the repository. [render.yaml](../render.yaml) creates
   one free Docker web service named `agentbank-ai` with health check `/api/health`.
3. Optional: set `OPENAI_API_KEY` in the service's environment (it is declared with `sync: false`, so
   it is never stored in the repository). Without it the Case Summary agent uses the template writer;
   all other behaviour is the same.
4. Open the service URL. Free services sleep after about 15 minutes idle, and the first request then
   takes about a minute. State resets on each restart.

Check a deployment:

```bash
curl https://<service>.onrender.com/api/health
```

Then run a case to approval in the UI and confirm the decision appears in the audit log.

## CI

[.github/workflows/ci.yml](../.github/workflows/ci.yml) runs three jobs on every push:

- **lint and tests:** `ruff check .` and `pytest -q`.
- **held-out evaluation reproduces:** regenerates the data, re-runs the held-out set with the template
  writer, and compares it with the committed `eval/results/test_template.json` case by case.
- **docker end-to-end:** builds the image, runs a case to human approval, approves it, checks the
  audit log and that the UI is served.
