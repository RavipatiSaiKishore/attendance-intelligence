"""Keep the regular test suite isolated from the local demo deployment."""

import os


def pytest_configure():
    # app.main constructs its default app during collection. Set the offline
    # defaults before that import, including after a hosted local cutover.
    os.environ.update({
        "ATTENDANCE_DATABASE_URL": "sqlite:///:memory:",
        "QDRANT_PATH": "",
        "QDRANT_URL": "",
        "REDIS_URL": "",
        "RETRIEVAL_EMBEDDING_PROVIDER": "token_hash",
        "RETRIEVAL_EMBEDDING_MODEL": "",
        "RETRIEVAL_EMBEDDING_DIMENSION": "32",
        "GENERATION_PROVIDER": "disabled",
        "GENERATION_MODEL": "",
        "GENERATION_PROMPT_VERSION": "attendance-v1",
        "GENERATION_TIMEOUT_SECONDS": "5",
        "GENERATION_DEADLINE_SECONDS": "8",
        "GENERATION_SECONDARY_PROVIDER": "disabled",
        "GROQ_API_KEY": "",
        "OPENROUTER_API_KEY": "",
    })
