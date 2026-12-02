import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

from competitorpulse.domain.price import Price, parse_price
from competitorpulse.domain.text import canonical_text
from competitorpulse.types import FieldChange, FieldName


@dataclass(frozen=True, slots=True)
class ListingValues:
    """What diffing needs, whether it comes from a fresh listing or a stored version."""

    title: str
    tagline: str
    description: str
    price_display: str
    price_key: str


@dataclass(frozen=True, slots=True)
class Listing:
    title: str
    tagline: str
    description: str
    price: Price

    @property
    def content_hash(self) -> str:
        content = json.dumps([self.title, self.tagline, self.description, self.price.key])
        return hashlib.sha256(content.encode()).hexdigest()

    def values(self) -> ListingValues:
        return ListingValues(
            self.title, self.tagline, self.description, self.price.display, self.price.key
        )


@dataclass(frozen=True, slots=True)
class IncompleteListing:
    missing: tuple[FieldName, ...]


def parse_listing(payload: Mapping[str, object]) -> Listing | IncompleteListing:
    """Read only the four allow-listed fields; any unusable one makes the listing incomplete."""
    title = canonical_text(payload.get("title"))
    tagline = canonical_text(payload.get("tagline"))
    price = canonical_text(payload.get("price"))
    description = canonical_text(payload.get("description"))
    if title and tagline and price and description:
        return Listing(title, tagline, description, parse_price(price))
    fields: tuple[tuple[FieldName, str | None], ...] = (
        ("title", title),
        ("tagline", tagline),
        ("price", price),
        ("description", description),
    )
    return IncompleteListing(tuple(name for name, value in fields if value is None))


def diff_fields(old: ListingValues, new: ListingValues) -> list[FieldChange]:
    changes: list[FieldChange] = []
    if old.title != new.title:
        changes.append({"field": "title", "from": old.title, "to": new.title})
    if old.tagline != new.tagline:
        changes.append({"field": "tagline", "from": old.tagline, "to": new.tagline})
    if old.price_key != new.price_key:
        changes.append({"field": "price", "from": old.price_display, "to": new.price_display})
    if old.description != new.description:
        changes.append({"field": "description", "from": old.description, "to": new.description})
    return changes
