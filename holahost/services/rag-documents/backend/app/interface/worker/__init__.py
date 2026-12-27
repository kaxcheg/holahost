"""The worker's interface — the compose file's `worker`, the peer of the application's
`interface/http/`: how a message drives the application, and how the process that reads
messages runs. Written once for both web stacks — each stack's worker entry point hands it
that stack's composition of the storage adapters (`scripts/worker_fastapi.py`,
`scripts/worker_django.py`). It imports nothing of the application's HTTP side."""
