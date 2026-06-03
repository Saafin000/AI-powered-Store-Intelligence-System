# Store Intelligence System

AI-powered retail analytics from raw CCTV footage.
**Purplle Tech Challenge 2026 — Round 2 Submission**

---

## Quick Start (5 commands)

```bash
git clone <repo-url> store-intelligence
cd store-intelligence
cp .env.example .env
docker compose build
docker compose up
```

API available at: `http://localhost:8000`  
Dashboard at: `http://localhost:8501`  
API docs at: `http://localhost:8000/docs`

---

## Running the Detection Pipeline

### Prerequisites
```bash
pip install -r requirements.txt
```

### Process all video clips and generate events
```bash
# Process all clips for both stores (outputs to data/events_output.jsonl)
python pipeline/run.py --store all --output data/events_output.jsonl

# Process a specific store
python pipeline/run.py --store ST1076 --output data/events_output.jsonl

# Process with live API feed (pipeline POSTs events as they are generated)
python pipeline/run.py --store all --live --api-url http://localhost:8000
```

### Feed pipeline output into the API
```bash
# Replay a previously generated events file
python pipeline/run.py --replay data/events_output.jsonl --api-url http://localhost:8000
```

### Video file placement
Place video files in the following structure:
```
Resources/
├── Store 1/
│   ├── CAM 3 - entry.mp4
│   ├── CAM 1 - zone.mp4
│   ├── CAM 2 - zone.mp4
│   └── CAM 5 - billing.mp4
└── Store 2/
    ├── entry 1.mp4
    ├── entry 2.mp4
    ├── zone.mp4
    └── billing_area.mp4
```

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/events/ingest` | Ingest detection events (1–500 per batch) |
| GET | `/stores/{id}/metrics` | Real-time KPIs |
| GET | `/stores/{id}/funnel` | Conversion funnel |
| GET | `/stores/{id}/heatmap` | Zone engagement heatmap |
| GET | `/stores/{id}/anomalies` | Active operational anomalies |
| GET | `/health` | System health and feed status |

### Example: ingest events
```bash
curl -X POST http://localhost:8000/events/ingest \
  -H "Content-Type: application/json" \
  -d @data/events_output.jsonl
```

### Example: get metrics
```bash
curl http://localhost:8000/stores/ST1076/metrics
curl http://localhost:8000/stores/ST1076/metrics?window=last_hour
```

---

## Running Tests

```bash
# All tests
python -m pytest tests/ -v

# Individual test suites
python tests/smoke_db.py           # DB schema + query layer (38 tests)
python tests/smoke_services.py     # Service layer (71 tests)
python -m pytest tests/test_api.py         # API integration (71 tests)
python -m pytest tests/test_analytics.py  # Analytics engine (41 tests)
```

---

## Environment Variables

See `.env.example` for all available settings.

Key variables:
```
DATABASE_PATH=data/store_intelligence.db
STORE_LAYOUT_PATH=sample_data/store_layout.json
POS_DATA_PATH=sample_data/pos_transactions.csv
LOG_LEVEL=INFO
QUEUE_SPIKE_WARN_THRESHOLD=5
QUEUE_SPIKE_CRITICAL_THRESHOLD=10
```

---

## Architecture

```
CCTV Videos
    ↓
pipeline/ (YOLOv8 + ByteTrack)
    ↓
POST /events/ingest
    ↓
SQLite (WAL mode)
    ↓
GET /stores/{id}/metrics | funnel | heatmap | anomalies
    ↓
Streamlit Dashboard (polls every 3s)
```

See `docs/DESIGN.md` for full architecture documentation.
See `docs/CHOICES.md` for technology decision rationale.
