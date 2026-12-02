import html

# The source may HTML-encode text that already contains an entity, so one pass is not enough.
_MAX_DECODE_PASSES = 5


def canonical_text(value: object) -> str | None:
    """Return the comparison form of a source text, or None if it is not a usable string."""
    if not isinstance(value, str):
        return None
    for _ in range(_MAX_DECODE_PASSES):
        decoded = html.unescape(value)
        if decoded == value:
            break
        value = decoded
    # str.split() treats every Unicode whitespace, including no-break space, as a separator.
    return " ".join(value.split()) or None
