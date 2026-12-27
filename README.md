# 🏏 Krikbuzz Live

### Real-Time Cricket Match Centre

A full-stack cricket match centre featuring ball-by-ball scoring, real-time WebSocket updates, AI-generated commentary, grounded match Q&A, fan chat, predictions and leaderboards.

<p align="center">
  <a href="https://krikbuzz-live-vaibhav-2026.netlify.app/"><strong>🚀 Live Demo</strong></a> ·
  <a href="https://krikbuzz-live-api-ai61.onrender.com/docs"><strong>API Documentation</strong></a> ·
  <a href="https://krikbuzz-live-api-ai61.onrender.com/api/health"><strong>API Health</strong></a>
</p>

## Application Screenshots

### Match Centre

![Krikbuzz Live match centre](docs/screenshots/01-match-centre.png)

### Grounded Ask Match

![Ask Match grounded answer](docs/screenshots/02-ask-match-grounded.png)

### Predictions and Leaderboard

![Predictions and leaderboard](docs/screenshots/03-predictions.png)

> Screenshots show the completed India AI Open 2026 demo match. Predictions are closed for this completed match.

---

## Overview

Krikbuzz Live is a full-stack cricket application designed to bring match information, fan interaction and AI-powered match insights together in one interface.

The application combines a React frontend, FastAPI backend, PostgreSQL persistence and WebSocket communication. Gemini AI powers ball commentary and contextual match questions using persisted match data.

**Demo note:** The currently deployed showcase uses a completed demo match (India AI Open 2026 Demo). It demonstrates the application workflow; it is not connected to an external official live-cricket data provider.

## Features

### 🏏 Match Centre
- Ball-by-ball scoring and innings tracking.
- Batting and bowling team score summaries.
- Over-by-over delivery information.
- Match and innings lifecycle management.
- Persistent match state in PostgreSQL.

### ⚡ Real-Time Updates
- WebSocket-based match updates.
- Reconnection and event replay support.
- PostgreSQL LISTEN/NOTIFY integration.
- Sequence-aware commentary delivery.

### 🤖 AI-Powered Features
- Gemini-generated ball commentary.
- Grounded Ask Match assistant.
- Answers based on persisted match data.
- Verified references to match and innings records.

### 👥 Fan Experience
- JWT-based authentication.
- Fan and Admin roles.
- Moderated fan chat.
- Persistent chat history.
- Match predictions and leaderboard functionality.

### 🔐 Backend Reliability
- SQLAlchemy ORM and Alembic migrations.
- PostgreSQL advisory locking for simulator ownership.
- Persistent background-job processing for commentary.
- Bounded retries and worker supervision.
- Controlled CORS configuration.

## Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React, TypeScript, Vite |
| Backend | Python, FastAPI |
| Database | PostgreSQL |
| ORM and Migrations | SQLAlchemy, Alembic |
| Real-Time Communication | WebSockets, PostgreSQL LISTEN/NOTIFY |
| Authentication | JWT |
| AI Integration | Google Gemini API |
| Frontend Hosting | Netlify |
| Backend Hosting | Render |
| Database Hosting | Supabase |

## Architecture

```text
                  FAN / ADMIN
                      |
                      v
             REACT + TYPESCRIPT
                  /       \
           HTTPS REST     WSS
                |           |
                v           v
             FASTAPI    WEBSOCKET
                |        MANAGER
                |           |
                +-----+-----+
                      |
                      v
              SUPABASE POSTGRESQL
                 /          \
                /            \
       CRICKET SIMULATOR   COMMENTARY WORKER
                                  |
                                  v
                              GEMINI AI
```

The backend uses PostgreSQL for persistent match state, commentary jobs, chat history and real-time event coordination.

### Deployment

- **Frontend:** Netlify
- **Backend:** Render Web Service
- **Database:** Supabase PostgreSQL
- **Background processing:** Embedded simulator and commentary worker runtime in the single-process backend deployment.

The free Render instance can sleep after inactivity, so the first request after a period of inactivity may take longer. This deployment is intended as a demonstration environment rather than a guaranteed always-on production service.

## Repository Structure

```text
krikbuzz-live/
│
├── ARCHITECTURE.md
├── README.md
├── .gitignore
│
├── docs/
│   └── screenshots/
│       ├── 01-match-centre.png
│       ├── 02-ask-match-grounded.png
│       └── 03-predictions.png
│
├── backend/
│   ├── alembic/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── db/
│   │   ├── domain/
│   │   ├── realtime/
│   │   ├── services/
│   │   ├── main.py
│   │   ├── worker.py
│   │   └── commentary_worker.py
│   ├── tests/
│   ├── alembic.ini
│   ├── requirements.txt
│   └── .env.example
│
└── frontend/
    ├── src/
    ├── package.json
    └── .env.example
```

## Local Development Setup

### Prerequisites

- Python 3.11+
- Node.js and npm
- PostgreSQL
- Google Gemini API key for AI features

### 1. Clone the repository

```bash
git clone https://github.com/VaibhavPalve65/krikbuzz-live.git
cd krikbuzz-live
```

### 2. Configure the backend

```powershell
cd backend

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

Copy-Item .env.example .env
```

Configure the required values in `backend/.env`, including your PostgreSQL connection string, JWT secret, Gemini API key and allowed CORS origins.

Apply database migrations:

```bash
python -m alembic upgrade head
```

Start the API:

```bash
uvicorn app.main:app --reload
```

The API will be available at:

`http://localhost:8000`

Interactive API documentation:

`http://localhost:8000/docs`

### 3. Start background workers locally

When running the workers separately, keep `RUN_EMBEDDED_WORKERS=false` in the backend environment.

Open separate backend terminal sessions:

```bash
python -m app.worker
```

```bash
python -m app.commentary_worker
```

### 4. Configure the frontend

Open another terminal:

```powershell
cd frontend

Copy-Item .env.example .env
```

Configure the local frontend environment:

```env
VITE_API_BASE_URL=http://localhost:8000
VITE_WS_BASE_URL=ws://localhost:8000
```

Install dependencies and run:

```bash
npm install
npm run dev
```

Open the local URL printed by Vite, usually:

`http://localhost:5173`

## Environment Variables

### Backend

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection URL |
| `JWT_SECRET_KEY` | JWT signing secret |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | Access-token expiry |
| `GEMINI_API_KEY` | Google Gemini API access |
| `GEMINI_MODEL` | Configured Gemini model |
| `CORS_ORIGINS` | Allowed frontend origins |
| `RUN_EMBEDDED_WORKERS` | Enables embedded workers for single-process deployments |

### Frontend

| Variable | Purpose |
|---|---|
| `VITE_API_BASE_URL` | Backend HTTP API origin |
| `VITE_WS_BASE_URL` | Backend WebSocket origin |

Never commit `.env` files, database passwords, JWT secrets or API keys.

## Testing

The backend includes tests covering:

- Scoring and innings lifecycle.
- Simulator and delivery processing.
- Commentary job processing.
- WebSocket connections and replay.
- Authentication and authorization.
- Predictions and leaderboard logic.
- Moderated fan chat.
- AI commentary and grounded match Q&A.
- Embedded worker startup, supervision and shutdown.
- Production configuration.

**Latest reported backend test run:** 230 passed, 0 failed.

Run the backend tests with:

```bash
pytest
```

## Production Demo

Try the deployed application:

- **Frontend:** https://krikbuzz-live-vaibhav-2026.netlify.app/
- **Backend:** https://krikbuzz-live-api-ai61.onrender.com/
- **API Docs:** https://krikbuzz-live-api-ai61.onrender.com/docs
- **Health Check:** https://krikbuzz-live-api-ai61.onrender.com/api/health

The deployed application has been manually tested for authentication, match data retrieval, AI commentary display, grounded Ask Match responses, chat persistence and cross-browser WebSocket chat delivery.

**Demo limitation:** The deployed application showcases a completed simulated India AI Open 2026 match. It is not connected to an external official live-cricket data provider. Predictions are closed because the demo match is completed.

---

## Evaluator Demo Access

A dedicated test account is available for project evaluation.

| Field | Value |
|---|---|
| Role | Fan |
| Email | evaluator@krikbuzz.live |
| Password | KrikbuzzDemo!2026 |

This account has ordinary Fan permissions and is intended exclusively for evaluating the public demo. No administrator credentials are shared.

---

## Feature Status and Verification

| Feature | Status |
|---|---|
| Match centre and scorecard | Working |
| Ball-by-ball match simulation | Completed demo match verified |
| Real-time WebSocket updates | Verified across two browsers |
| AI-generated commentary | Displayed in deployed demo |
| Grounded Ask Match | Successful match-grounded response verified |
| Fan authentication | Signup and fresh login verified |
| Fan chat | Persistence and cross-browser delivery verified |
| Predictions and leaderboard | Available; submissions closed for completed match |
| Responsive interface | Checked at desktop, tablet and mobile widths |

---

## AI Usage Log and Approach

AI tools were used during both development and runtime application functionality.

### Development tools

| Tool | Usage |
|---|---|
| ChatGPT | Architecture planning, debugging assistance, implementation review and documentation support. |
| Antigravity | AI-assisted coding, code navigation, refactoring and debugging. |
| Google Gemini API | Runtime AI integration for cricket commentary and match-related questions. |

AI-assisted suggestions and code changes were reviewed and integrated by the developer, with automated testing and manual verification used to validate the application.

### Runtime AI integration

**1. AI-generated commentary**

Gemini generates contextual cricket commentary using persisted match information. Commentary processing runs asynchronously so AI response latency does not block the deterministic scoring workflow.

**2. Ask Match**

Fans can ask questions about the match. The backend provides relevant persisted match and innings context to Gemini and returns contextual answers with supporting references where available.

**3. Deterministic scoring**

Cricket scoring, innings progression and match results are managed by application logic. Gemini does not calculate or modify authoritative match scores.

### Human review and validation

Development involved reviewing AI-assisted suggestions, integrating changes into the application and validating important workflows through automated tests and manual browser testing.

AI-generated commentary and answers are treated as assistive content, not guaranteed error-free or authoritative cricket records.

---

## Architecture Documentation

For the detailed system architecture, refer to **[ARCHITECTURE.md](ARCHITECTURE.md)**.

It covers:

- High-level system architecture and component responsibilities.
- Frontend, backend and database interactions.
- Cricket scoring and match event data flow.
- WebSocket communication and reconnection.
- Gemini integration and grounded match context.
- Authentication and security considerations.
- Background worker lifecycle and engineering trade-offs.
- Deployment architecture, limitations and future improvements.

---

## Author

**Vaibhav Palve**

Full Stack Software Developer

[GitHub](https://github.com/VaibhavPalve65)

---

*Built to explore real-time application architecture, persistent background processing and practical AI integration in a full-stack cricket experience.*