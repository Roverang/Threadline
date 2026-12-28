"""Check the configured Gemini model with harmless sample text.

Usage, from the backend directory with GEMINI_API_KEY set in .env or the environment:
    python -m scripts.check_gemini

Makes four small API requests and does not touch the database.
"""

import math

from app.config import get_settings
from app.embeddings import GeminiEmbedder
from app.gemini import ProviderRejected, ProviderUnavailable

# No query shares a significant word with its answer, so word matching would not pass.
SAMPLES = {
    "How much vacation do I get?": "Employees receive twenty-five days of paid annual leave.",
    "My laptop is broken": "Report faulty computer hardware to the IT help desk.",
    "When can I get my money back?": "Refunds are issued within five business days of a return.",
}


def similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.hypot(*a) * math.hypot(*b))


def main() -> None:
    settings = get_settings()
    if settings.gemini_api_key is None:
        raise SystemExit("GEMINI_API_KEY is not set.")
    embedder = GeminiEmbedder(
        settings.gemini_api_key.get_secret_value(),
        settings.embedding_model,
        settings.embedding_dimensions,
    )
    answers = list(SAMPLES.values())
    try:
        documents = embedder.embed_documents(answers)
        queries = [embedder.embed_query(query) for query in SAMPLES]
    except (ProviderUnavailable, ProviderRejected) as error:
        raise SystemExit(f"FAILED: {error}") from None

    passed = True
    for (query, answer), vector in zip(SAMPLES.items(), queries, strict=True):
        scores = [similarity(vector, document) for document in documents]
        best = answers[scores.index(max(scores))]
        passed &= best == answer
        print(f"{'ok  ' if best == answer else 'MISS'} {max(scores):.3f}  {query} -> {best}")
    print(f"{embedder.key}: {'passed' if passed else 'FAILED'}")
    raise SystemExit(not passed)


if __name__ == "__main__":
    main()
