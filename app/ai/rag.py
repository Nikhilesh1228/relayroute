import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.delivery import Delivery, DeliveryEvent
from app.schemas.ai import RagCitation, RagQueryResponse

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "can",
        "do",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "the",
        "to",
        "what",
        "when",
        "where",
        "which",
        "with",
    }
)


@dataclass(frozen=True)
class _KnowledgeDoc:
    source_id: str
    source_type: Literal["delivery", "policy"]
    title: str
    content: str


POLICY_DOCS: tuple[_KnowledgeDoc, ...] = (
    _KnowledgeDoc(
        source_id="policy-relay-handoff",
        source_type="policy",
        title="Relay Handoff Protocol",
        content=(
            "Couriers with an assigned, picked_up, or in_transit delivery can propose a "
            "time-bound relay handoff offer with a meetup coordinate and reason. Another "
            "courier accepts the offer before expiry, atomically swapping courier ownership "
            "and incrementing relay_count."
        ),
    ),
    _KnowledgeDoc(
        source_id="policy-hitl-dispatch",
        source_type="policy",
        title="Dispatcher HITL Escalation Policy",
        content=(
            "Cancelling an active picked_up or in_transit delivery, or reassigning a delivery "
            "that already has an active courier or multiple relays, requires dispatcher "
            "human-in-the-loop approval before mutating PostgreSQL state."
        ),
    ),
    _KnowledgeDoc(
        source_id="policy-geo-eta",
        source_type="policy",
        title="Redis GEO & ETA Estimation Policy",
        content=(
            "Courier live latitude and longitude coordinates are indexed in Redis GEO with "
            "a 90 second presence TTL. Route distance uses Haversine kilometers between "
            "pickup and dropoff coordinates with an urban courier speed estimate of 25 km/h."
        ),
    ),
)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_km = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * (
        math.sin(dlon / 2) ** 2
    )
    return round(2 * radius_km * math.asin(math.sqrt(a)), 2)


def estimate_eta_minutes(distance_km: float, speed_kmh: float = 25.0) -> int:
    return max(5, round((distance_km / speed_kmh) * 60))


def tokenize(text: str) -> list[str]:
    raw = re.findall(r"[a-z0-9_]+", text.lower())
    tokens: list[str] = []
    for word in raw:
        if word in _STOPWORDS or len(word) < 2:
            continue
        tokens.append(word[:-1] if word.endswith("s") and len(word) > 4 else word)
    return tokens


def _score_docs(
    query_tokens: list[str], docs: list[_KnowledgeDoc]
) -> list[tuple[int, float, list[str]]]:
    if not query_tokens or not docs:
        return []
    doc_tokens_list = [tokenize(f"{doc.title} {doc.content}") for doc in docs]
    total_docs = len(doc_tokens_list)
    df: Counter[str] = Counter()
    for tokens in doc_tokens_list:
        df.update(set(tokens))

    def idf(term: str) -> float:
        return math.log((total_docs + 1) / (df.get(term, 0) + 1)) + 1.0

    q_tf = Counter(query_tokens)
    q_vec = {term: (count / len(query_tokens)) * idf(term) for term, count in q_tf.items()}
    q_norm = math.sqrt(sum(val * val for val in q_vec.values()))
    if q_norm == 0.0:
        return []

    scored: list[tuple[int, float, list[str]]] = []
    for idx, d_tokens in enumerate(doc_tokens_list):
        if not d_tokens:
            continue
        d_tf = Counter(d_tokens)
        d_vec = {term: (count / len(d_tokens)) * idf(term) for term, count in d_tf.items()}
        d_norm = math.sqrt(sum(val * val for val in d_vec.values()))
        if d_norm == 0.0:
            continue
        dot = sum(q_vec[term] * d_vec[term] for term in q_vec if term in d_vec)
        cosine = dot / (q_norm * d_norm)
        matched = sorted(set(q_vec).intersection(d_vec))
        bonus = 0.05 * len(matched) if matched else 0.0
        scored.append((idx, round(min(1.0, cosine + bonus), 4), matched))
    return scored


def query_delivery_knowledge(
    db: Session,
    *,
    query: str,
    delivery_id: str | None = None,
    limit: int = 3,
) -> RagQueryResponse:
    settings = get_settings()
    docs: list[_KnowledgeDoc] = list(POLICY_DOCS)

    if delivery_id:
        delivery = db.get(Delivery, delivery_id)
        if delivery is not None:
            events = list(
                db.scalars(
                    select(DeliveryEvent)
                    .where(DeliveryEvent.delivery_id == delivery.id)
                    .order_by(DeliveryEvent.created_at)
                )
            )
            dist = haversine_km(
                delivery.pickup_latitude,
                delivery.pickup_longitude,
                delivery.dropoff_latitude,
                delivery.dropoff_longitude,
            )
            eta = estimate_eta_minutes(dist)
            timeline = ", ".join(ev.event_type for ev in events) or "created"
            docs.append(
                _KnowledgeDoc(
                    source_id=delivery.id,
                    source_type="delivery",
                    title=f"Delivery {delivery.id[:8]} ({delivery.status})",
                    content=(
                        f"Status {delivery.status}, relay_count={delivery.relay_count}, "
                        f"distance_km={dist}, eta_minutes={eta}, pickup={delivery.pickup_address}, "
                        f"dropoff={delivery.dropoff_address}, timeline=[{timeline}], "
                        f"package={delivery.package}."
                    ),
                )
            )

    ranked = _score_docs(tokenize(query), docs)
    ranked.sort(key=lambda item: item[1], reverse=True)

    citations: list[RagCitation] = []
    for idx, score, matched in ranked:
        if score < settings.rag_min_similarity or not matched:
            continue
        doc = docs[idx]
        citations.append(
            RagCitation(
                source_id=doc.source_id,
                source_type=doc.source_type,
                title=doc.title,
                snippet=doc.content,
                similarity_score=score,
                matched_terms=matched,
            )
        )
        if len(citations) >= limit:
            break

    if not citations:
        answer = (
            f"No grounded delivery records or dispatch policies matched '{query}' "
            "above the similarity threshold."
        )
    else:
        answer = " | ".join(f"[{c.title}] {c.snippet}" for c in citations)

    return RagQueryResponse(query=query, grounded=True, answer=answer, citations=citations)
