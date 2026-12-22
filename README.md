# krikbuzz-live
A real-time cricket match centre with live ball-by-ball scoring, WebSocket streaming, fan predictions, leaderboard, AI commentary and match Q&amp;A.

## Project foundation

- `frontend/` — React + Vite + TypeScript client
- `backend/` — FastAPI application with SQLAlchemy, Alembic, PostgreSQL and Gemini dependencies
- `GET /api/health` — returns `{ "status": "ok" }`

### Run the frontend

```bash
cd frontend
npm install
npm run dev
```

### Run the backend

```bash
cd backend
python -m venv .venv
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

### Run the standalone simulator worker

The simulator runs independently from FastAPI and uses PostgreSQL advisory
locking to ensure only one worker is active:

```bash
cd backend
python -m app.worker
```
