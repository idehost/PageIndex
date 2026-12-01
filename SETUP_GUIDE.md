# PageIndex Production Deployment on Railway

## Architecture

```
┌──────────────────────────────────────────────────────────────────────┐
│                        Railway Project                               │
│                                                                      │
│  ┌────────────────────┐     ┌──────────────────┐                    │
│  │  PageIndex API     │────▶│  LiteLLM Proxy   │──▶ OpenAI / etc   │
│  │  FastAPI :8000     │     │  :8080           │                    │
│  │                    │     │  llm.railway     │                    │
│  │                    │     │  .internal       │                    │
│  └──┬──────────┬──────┘     └──────────────────┘                    │
│     │          │                                                     │
│     ▼          ▼                                                     │
│  ┌──────┐  ┌──────┐   ┌────────────┐                               │
│  │ PG   │  │Redis │   │  Volume    │                                │
│  │      │  │      │   │  /data/pdfs│                                │
│  │trees │  │cache │   │  PDF files │                                │
│  │meta  │  │TTLs  │   │  persistent│                                │
│  └──────┘  └──────┘   └────────────┘                                │
└──────────────────────────────────────────────────────────────────────┘
```

## What lives where

| Data              | Storage       | Survives redeploy? | Survives service delete? |
|-------------------|---------------|--------------------|--------------------------|
| Tree JSON indexes | PostgreSQL    | Yes                | Yes (separate service)   |
| Document metadata | PostgreSQL    | Yes                | Yes                      |
| Uploaded PDFs     | Railway Volume| Yes                | No (bound to service)    |
| Hot tree cache    | Redis (1h TTL)| Yes (until TTL)    | No                       |
| Search results    | Redis (30m)   | Yes (until TTL)    | No                       |
| Doc status        | Redis (30s)   | Yes (until TTL)    | No                       |

---

## Step-by-step setup

### 1. Fork the PageIndex repo

```bash
git clone https://github.com/YOUR_USERNAME/PageIndex.git
cd PageIndex
```

### 2. What is in this repo

The PageIndex library itself is not kept here. It is installed from PyPI at
the version pinned in `requirements.txt`. This repo holds only the API server
around it:

```
PageIndex/
├── requirements.txt     # pins pageindex, litellm and the server packages
├── server.py            # FastAPI server
├── config.py            # settings read from environment variables
├── db.py                # PostgreSQL layer
├── cache.py             # Redis caching
├── storage.py           # Volume file storage
├── models.py            # API schemas
├── Dockerfile           # container build
├── railway.toml         # Railway config
├── tests/               # run before every update is merged
└── .github/             # Dependabot and the CI workflow
```

### 3. Push to GitHub

```bash
git add -A
git commit -m "Add production Railway deployment with PG/Redis/Volume"
git push origin main
```

### 4. Add PostgreSQL to your Railway project

1. Open your Railway project (where LiteLLM already runs)
2. Click **"+ New"** → **"Database"** → **"PostgreSQL"**
3. Railway creates the service with auto-generated credentials
4. Note: Railway auto-exposes `PGHOST`, `PGPORT`, etc. as service variables

### 5. Add Redis to your Railway project

1. Click **"+ New"** → **"Database"** → **"Redis"**
2. Railway creates the service with `REDIS_URL` variable

### 6. Deploy PageIndex service

1. Click **"+ New"** → **"GitHub Repo"**
2. Select your forked PageIndex repo
3. Railway detects the Dockerfile and starts building

### 7. Attach a Volume

1. Click the PageIndex service
2. Go to **Settings** → **Volumes**
3. Click **"+ New Volume"**
4. Mount path: `/data/pdfs`
5. Size: start with 1GB, scale as needed

### 8. Configure environment variables

Click PageIndex service → **Variables** tab → Add these:

```
# LiteLLM connection, over Railway's private network.
# The port must be the one LiteLLM listens on (8080).
LITELLM_PROXY_URL = http://llm.railway.internal:8080
# A virtual key created in the LiteLLM UI for PageIndex. Not the master key.
LITELLM_PROXY_KEY = sk-your-litellm-key

# PostgreSQL (use Railway variable references)
PGHOST = ${{Postgres.PGHOST}}
PGPORT = ${{Postgres.PGPORT}}
PGDATABASE = ${{Postgres.PGDATABASE}}
PGUSER = ${{Postgres.PGUSER}}
PGPASSWORD = ${{Postgres.PGPASSWORD}}

# Redis (use Railway variable reference)
REDIS_URL = ${{Redis.REDIS_URL}}

# Model default. Must be a model name that exists in the LiteLLM proxy.
PAGEINDEX_DEFAULT_MODEL = gpt-4o-2024-11-20

# Protects this API. Callers send it as "Authorization: Bearer <key>".
PAGEINDEX_API_KEY = a-long-random-string

# Storage
STORAGE_VOLUME_PATH = /data/pdfs
```

> **Important:** The `${{ServiceName.VAR}}` syntax is Railway's variable
> referencing. It injects the actual value at deploy time, keeping credentials
> out of your code.

### 9. Enable public networking

PageIndex service → **Settings** → **Networking**:
- Click **"Generate Domain"** for a public URL
- Or add a custom domain

### 10. Verify deployment

```bash
curl https://your-pageindex.up.railway.app/health
```

Expected response:
```json
{
  "status": "healthy",
  "service": "pageindex",
  "version": "1.0.0",
  "litellm_proxy": "http://llm.railway.internal:8080",
  "litellm": {
    "status": "healthy",
    "models": 12,
    "default_model": "gpt-4o-2024-11-20",
    "default_model_listed": true
  },
  "database": {
    "status": "healthy",
    "pool_size": 2,
    "pool_free": 2,
    "pool_used": 0
  },
  "redis": {
    "status": "healthy",
    "used_memory_human": "1.02M",
    "connected_clients": 1
  },
  "storage": {
    "status": "healthy",
    "path": "/data/pdfs",
    "total_gb": 1.0,
    "free_gb": 0.98
  },
  "documents": {
    "total": 0
  }
}
```

---

## API reference

### POST /v1/index
Upload and index a document.

```bash
curl -X POST https://pageindex.up.railway.app/v1/index \
  -H "Authorization: Bearer your-api-key" \
  -F "file=@./annual-report.pdf" \
  -F "model=gpt-4o"
```

### GET /v1/documents/{doc_id}
Check processing status.

### GET /v1/documents
List all documents (paginated).

### GET /v1/tree/{doc_id}
Get tree JSON. Served from Redis cache when available.

### POST /v1/search
Reasoning-based tree search (retrieval only). Results cached in Redis.

```bash
curl -X POST https://pageindex.up.railway.app/v1/search \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your-api-key" \
  -d '{"doc_id": "pi-abc123", "query": "What is the revenue?", "model": "gpt-4o"}'
```

### POST /v1/rag
Full pipeline: search → context → answer.

```bash
curl -X POST https://pageindex.up.railway.app/v1/rag \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your-api-key" \
  -d '{"doc_id": "pi-abc123", "query": "Summarize financial results"}'
```

### DELETE /v1/documents/{doc_id}
Delete document from PG, Redis, and Volume.

### GET /v1/cache/stats
Redis cache hit/miss statistics.

### POST /v1/cache/invalidate/{doc_id}
Force-clear cached data for a document.

---

## How LiteLLM integration works

Every LLM call goes to your LiteLLM proxy. At startup `server.py` points the
LiteLLM library at the proxy:

```python
os.environ["OPENAI_API_BASE"] = "http://llm.railway.internal:8080/v1"
os.environ["OPENAI_API_KEY"]  = "<LITELLM_PROXY_KEY>"
```

It then sends each model name to the proxy unchanged, so a model works here
exactly when it exists in the proxy. Use the name shown in the LiteLLM UI:

```bash
curl -X POST .../v1/rag -d '{"doc_id":"...", "query":"...", "model":"gpt-4o"}'
curl -X POST .../v1/rag -d '{"doc_id":"...", "query":"...", "model":"claude-sonnet-4-6"}'
```

`GET /health` checks this connection. Its `litellm` block says:

| `status` | Meaning |
|----------|---------|
| `healthy` | The URL, port and key all work. |
| `unreachable` | Wrong URL or port, or LiteLLM is down. |
| `unauthorized` | LiteLLM rejected `LITELLM_PROXY_KEY`. |

`default_model_listed: false` means `PAGEINDEX_DEFAULT_MODEL` is not a model
this key can see in the proxy.

---

## How updates work

1. VectifyAI publishes a new PageIndex release on PyPI.
2. Dependabot opens a PR that bumps the `pageindex` line in `requirements.txt`.
3. The CI workflow installs it and runs the tests against a real PostgreSQL
   and Redis: upload, index, search, answer, delete.
4. If the tests pass and it is a plain release, the PR merges on its own.
5. Railway sees the push to `main` and redeploys.

If the tests fail, the PR stays open and the running service is untouched.

To undo an update, open the merged PR in GitHub and click Revert. Railway
redeploys the previous version.

To run the tests yourself you need PostgreSQL and Redis running locally:

```bash
pip install -r requirements.txt pytest
PGHOST=localhost PGUSER=postgres PGPASSWORD=postgres PGDATABASE=pageindex   REDIS_URL=redis://localhost:6379/0 pytest
```

Without `PGHOST` set, only the tests that need no services run.

---

## Data flow walkthrough

### Indexing (POST /v1/index)

```
Client uploads PDF
  → FastAPI validates (size, type)
  → File stored on Railway Volume (/data/pdfs/{shard}/{doc_id}/)
  → Metadata row created in PostgreSQL (status: processing)
  → Background task starts (concurrency-limited)
    → PageIndex reads PDF from Volume
    → LLM calls go through LiteLLM proxy
    → Tree JSON written to PostgreSQL (jsonb column)
    → Tree pre-cached in Redis (1h TTL)
    → Status updated to "completed"
```

### Query (POST /v1/rag)

```
Client sends query + doc_id
  → Check Redis for cached search result (30m TTL)
  → If cache miss:
    → Load tree from Redis cache (1h TTL)
    → If Redis miss: load from PostgreSQL, re-cache
    → Build search prompt with tree structure
    → LLM reasons over tree (via LiteLLM proxy)
    → Extract context from matched nodes
    → Cache search result in Redis
  → Generate answer with context (via LiteLLM proxy)
  → Return answer + sources + reasoning trace
```

---

## Production checklist

- [ ] PostgreSQL added to Railway project
- [ ] Redis added to Railway project
- [ ] Volume attached at `/data/pdfs`
- [ ] All env vars configured with Railway variable references
- [ ] Public domain generated
- [ ] Health check returns "healthy" for all services
- [ ] Test indexing: upload a PDF and verify tree generation
- [ ] Test RAG: query the indexed document
- [ ] Set PAGEINDEX_API_KEY for auth (optional but recommended)
- [ ] Monitor: check Railway metrics for memory/CPU after first indexing

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Health check shows DB "unhealthy" | PG credentials wrong | Verify `${{Postgres.PGHOST}}` reference |
| Redis "disabled" | REDIS_URL not set | Add `${{Redis.REDIS_URL}}` to variables |
| Volume "not writable" | Volume not attached | Settings → Volumes → attach at `/data/pdfs` |
| "Too many documents processing" (429) | Hit concurrent limit | Wait or increase `MAX_CONCURRENT_INDEXING` |
| LLM call failed (502), or every document fails | Proxy URL, port or key wrong | Open `/health` and read the `litellm` block |
| A model works in LiteLLM but not here | Model name differs | Use the exact name from the LiteLLM UI |
| Tree generation timeout | Large PDF + slow model | Use `max_pages_per_node=5` or faster model |
| OOM during indexing | Large PDF on small plan | Upgrade Railway plan or limit PDF size |
