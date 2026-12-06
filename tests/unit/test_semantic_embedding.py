import json
from io import BytesIO

import pytest

from app.stores.vector.embedding import OllamaEmbedder


def test_local_embedding_transport_and_index_identity(monkeypatch):
    embedder = OllamaEmbedder("http://127.0.0.1:11434", "example-model", 3, 5)

    def respond(request, *, timeout):
        assert request.full_url == "http://127.0.0.1:11434/api/embed"
        assert timeout == 5
        assert json.loads(request.data) == {"model": "example-model", "input": "check-in", "truncate": False}
        return BytesIO(b'{"embeddings":[[0.2,0.4,0.6]]}')

    monkeypatch.setattr(embedder.opener, "open", respond)
    assert embedder.embed("check-in") == [0.2, 0.4, 0.6]
    assert embedder.collection != OllamaEmbedder("http://localhost:11434", "other-model", 3, 5).collection


@pytest.mark.parametrize("body", [b'{"embeddings":[[1,2]]}', b'{"embeddings":[[0,0,0]]}',
                                  b'{"embeddings":[[1,2,NaN]]}'])
def test_bad_embeddings_are_rejected(monkeypatch, body):
    embedder = OllamaEmbedder("http://localhost:11434", "example-model", 3, 5)
    monkeypatch.setattr(embedder.opener, "open", lambda *args, **kwargs: BytesIO(body))
    with pytest.raises(ValueError):
        embedder.embed("check-in")
