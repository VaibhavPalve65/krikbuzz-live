# Krikbuzz Live — System Architecture

## 1. Overview

Krikbuzz Live is a full-stack cricket match centre designed around deterministic match simulation, persistent match data, real-time event delivery and AI-assisted cricket insights.

The system uses a React frontend, FastAPI backend and PostgreSQL database. WebSockets deliver live match updates, while background workers handle match simulation and AI commentary generation.

**Core architectural principles:**
- PostgreSQL is the persistent source of truth.
- Cricket scoring and match state transitions are deterministic.
- WebSockets distribute updates; they are not the primary data store.
- AI generates commentary and contextual answers, not authoritative match scores.
- Background processing is coordinated to prevent duplicate simulator ownership.

## 2. High-Level Architecture

```text
                 FAN / ADMIN
                     |
                     v
          REACT + TYPESCRIPT + VITE
                     |
          +----------+-----------+
          |                      |
          v                      v
       HTTP REST              WebSocket
          |                      |
          +----------+-----------+
                     |
                     v
              FASTAPI BACKEND
                     |
       +-------------+-------------+
       |             |             |
       v             v             v
   MATCH APIs    AUTH / CHAT    AI SERVICES
       |             |             |
       |             |             v
       |             |         GOOGLE GEMINI
       |             |
       +-------------+
                     |
                     v
             SQLALCHEMY ORM
                     |
                     v
               POSTGRESQL
                     |
          +----------+-----------+
          |                      |
          v                      v
    MATCH SIMULATOR       COMMENTARY WORKER
          |                      |
          +----------+-----------+
                     |
                     v
             PERSISTENT EVENTS
             AND MATCH RECORDS
                     |
                     v
         POSTGRESQL LISTEN/NOTIFY
                     |
                     v
             WEBSOCKET CLIENTS
```

The diagram represents the logical system. In the deployed configuration, worker supervisors can run inside the FastAPI service, while standalone worker entry points are also available for separate execution.

## 3. Technology Stack

| Layer | Technology | Responsibility |
|---|---|---|
| Frontend | React, TypeScript, Vite | User interface and interaction |
| Backend | Python, FastAPI | APIs, application logic and WebSockets |
| Database | PostgreSQL | Persistent match and application data |
| ORM | SQLAlchemy 2 | Database access and persistence |
| Migrations | Alembic | Database schema evolution |
| Real-time | WebSockets | Live match and chat delivery |
| Event coordination | PostgreSQL LISTEN/NOTIFY | Database-backed event notification |
| Authentication | JWT | Authenticated sessions and role access |
| AI | Google Gemini API | Commentary and contextual match questions |
| Frontend hosting | Netlify | Web application deployment |
| Backend hosting | Render | API and worker runtime |
| Database hosting | Supabase | Managed PostgreSQL |

## 4. Major Components

### 4.1 Frontend

The React application provides:

- Match centre and scorecard.
- Innings and delivery information.
- Live updates through WebSockets.
- AI commentary and Ask Match.
- Fan chat and moderation feedback.
- Match predictions and leaderboards.
- Fan and admin experiences.

The frontend uses HTTP APIs for actions and data retrieval and WebSockets for real-time updates.

### 4.2 FastAPI Backend

The backend owns application rules and exposes the HTTP and WebSocket interfaces.

Its responsibilities include:

- Match and innings data retrieval.
- Ball-by-ball scoring and match state management.
- User authentication and role-based access.
- Chat submission and moderation.
- Prediction submission and leaderboard functionality.
- AI commentary and contextual question processing.
- WebSocket connection management and event delivery.

### 4.3 PostgreSQL

PostgreSQL stores the persistent application state.

The logical data model includes:

| Domain | Purpose |
|---|---|
| Match | Teams, match status and result |
| Innings | Batting, bowling and innings state |
| Deliveries | Ball-level scoring and wicket information |
| Users | Authenticated fan and admin identities |
| Chat messages | Persisted fan messages and moderation state |
| Predictions | Fan selections associated with match context |
| Commentary | Generated commentary associated with match events |
| Worker jobs | Background processing and job coordination |

The exact ORM models and database columns are defined in the backend models and Alembic migrations.

### 4.4 Cricket Simulator

The simulator produces the demo match's ball-by-ball progression.

The scoring workflow is deterministic: cricket events are processed by application logic, persisted in PostgreSQL and reflected in the match state.

A PostgreSQL advisory lock ensures that only one simulator instance owns the match simulation at a time.

### 4.5 Commentary Worker

Commentary generation is processed asynchronously.

The worker uses persisted match context and background jobs to coordinate commentary generation. Job leasing and bounded retry behaviour help prevent duplicate processing and uncontrolled restart loops.

### 4.6 AI Integration

Google Gemini is used for two primary capabilities:

1. AI-generated ball commentary using match context.
2. Ask Match responses using persisted match and innings information.

The application supplies relevant match context to the AI service. AI output is intended to explain and contextualise the match, not modify authoritative scores or results.

AI-generated responses may still require verification and are not treated as guaranteed factual outputs.

## 5. Important Data Flows

### 5.1 Ball-by-Ball Match Updates

1. The simulator processes the next delivery.
2. Application logic calculates the scoring and innings state.
3. Updated match data and event records are persisted.
4. PostgreSQL notification mechanisms make new events available to subscribers.
5. The backend distributes updates through WebSockets.
6. Connected clients update the match centre.

### 5.2 Reconnection and Event Replay

The frontend maintains event sequence information when receiving updates.

When a WebSocket connection is re-established, the client supplies its latest known match and commentary sequence positions. The backend uses those cursors to resume delivery rather than relying only on events received during the active connection.

### 5.3 AI Commentary

1. A relevant match event is persisted.
2. Commentary work is scheduled.
3. A worker obtains and processes the job.
4. Relevant match context is supplied to Gemini.
5. Generated commentary is persisted.
6. Clients receive the resulting commentary through the application delivery flow.

### 5.4 Ask Match

1. A fan submits a match-related question.
2. The backend retrieves relevant persisted match context.
3. The context is supplied to Gemini.
4. The generated response is returned with supporting match references where available.

## 6. Security and Access Control

The application incorporates:

- JWT-based authentication.
- Fan and admin roles.
- Authenticated access to protected operations.
- Chat moderation and rate limiting.
- Configurable CORS origin restrictions.
- WebSocket origin validation.
- Environment-based configuration for database and AI credentials.

Secrets and deployment credentials are supplied through environment variables rather than committed application configuration files.

## 7. Reliability and Engineering Trade-offs

### PostgreSQL as the coordination layer

PostgreSQL is used for persistent storage, event notifications and simulator ownership coordination.

**Trade-off:** This reduces the need for an additional message broker in the current application, but couples background coordination to database availability.

### Single-service worker deployment

The deployed free-tier configuration can run embedded simulator and commentary worker supervisors inside the FastAPI process using `RUN_EMBEDDED_WORKERS`.

Standalone worker entry points are also available.

**Trade-off:** This simplifies deployment and avoids maintaining another service, but background execution shares the web service's memory and CPU limits.

### Deterministic scoring

Scores are calculated by application logic rather than generated by an AI model.

**Trade-off:** AI is used for interpretation and commentary, while match state remains reproducible and authoritative within the application.

### Reconnection and event cursors

Sequence-aware event replay helps clients recover from temporary connection interruptions.

**Trade-off:** Persisting and tracking event positions adds backend and client-side complexity, but improves continuity.

### Free-tier hosting

The current deployment uses free-tier hosting services.

**Trade-off:** The service may sleep after inactivity and has constrained resources. It is a demonstration deployment, not a guaranteed always-on production cricket platform.

## 8. Current Limitations and Next Steps

The current public deployment demonstrates a completed simulated match and is not connected to an official external live-cricket data provider.

Potential future improvements:

1. Integrate a licensed live-cricket data feed.
2. Introduce a dedicated scalable worker deployment.
3. Add stronger AI response evaluation and observability.
4. Improve load testing and event delivery monitoring.
5. Add broader automated end-to-end testing.
6. Expand prediction analytics and match insights.

## 9. Deployment Architecture

| Component | Deployment |
|---|---|
| Frontend | Netlify |
| Backend API | Render |
| PostgreSQL | Supabase |
| AI integration | Google Gemini API |
| Background processing | Embedded worker supervisors in the backend deployment |

The frontend and backend communicate using configured HTTP and WebSocket base URLs. CORS and WebSocket origin restrictions are configured for the deployed frontend.

---

**Architecture summary:** Krikbuzz Live combines deterministic cricket simulation, PostgreSQL-backed persistence, WebSocket event delivery and Gemini-powered match intelligence in a single full-stack application.