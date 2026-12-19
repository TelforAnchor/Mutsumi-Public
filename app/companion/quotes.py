"""Normalize companion quote metadata before storage or prompt composition."""


def normalize_quote(raw: object) -> dict[str, str] | None:
    if not isinstance(raw, dict) or raw.get("kind") not in ("reading", "message"):
        return None
    quote = {"kind": raw["kind"]}
    for field, limit in (("id", 80), ("author", 60), ("title", 140), ("snippet", 240)):
        value = raw.get(field)
        if field == "id" and type(value) is int:
            value = str(value)
        if isinstance(value, str) and (value := value.strip()):
            quote[field] = value[:limit]
    if any(field in quote for field in ("id", "title", "snippet")):
        return quote
    return None
