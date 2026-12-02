from competitorpulse.summaries.prompt import PROMPT_VALUE_MAX_CHARS, SYSTEM_PROMPT, build_messages
from competitorpulse.types import FieldChange


def change(field, old, new) -> FieldChange:
    return {"field": field, "from": old, "to": new}


PRICE = change("price", "$39/mo", "$29/mo")
TAGLINE = change("tagline", "Simple CRM for small teams", "The CRM small teams love")


def user_text(kind="content", fields=(PRICE, TAGLINE), title="Acme CRM") -> str:
    return build_messages("acme-crm", title, kind, list(fields))[-1]["content"]


def test_user_message_format():
    assert user_text() == (
        'Competitor "acme-crm" (Acme CRM): the listing changed.\n'
        'price: "$39/mo" -> "$29/mo"\n'
        'tagline: "Simple CRM for small teams" -> "The CRM small teams love"\n'
        "Unchanged: title, description."
    )


def test_quotes_inside_values_are_escaped():
    quoted = change("tagline", 'The "simple" CRM', "Café CRM \\ more")
    assert user_text(fields=[quoted]).splitlines()[1] == (
        'tagline: "The \\"simple\\" CRM" -> "Café CRM \\\\ more"'
    )


def test_relisted_first_line():
    first = user_text("relisted").splitlines()[0]
    assert first == (
        'Competitor "acme-crm" (Acme CRM): the listing was unavailable and is back with changes.'
    )


def test_delisted_uses_the_generic_first_line():
    assert user_text("delisted").splitlines()[0].endswith(": the listing changed.")


def test_price_line_comes_first_whatever_the_input_order():
    lines = user_text(fields=(TAGLINE, PRICE)).splitlines()
    assert lines[1].startswith("price: ")
    assert lines[2].startswith("tagline: ")


def test_unchanged_line_is_omitted_when_everything_changed():
    fields = [
        change("title", "A", "B"),
        change("tagline", "a", "b"),
        change("price", "$1", "$2"),
        change("description", "d", "e"),
    ]
    text = user_text(fields=fields)
    assert "Unchanged" not in text
    assert [line.split(":")[0] for line in text.splitlines()[1:]] == [
        "price",
        "title",
        "tagline",
        "description",
    ]


def test_unchanged_line_keeps_the_fixed_order():
    text = user_text(fields=[change("tagline", "a", "b")])
    assert text.splitlines()[-1] == "Unchanged: title, price, description."


def test_long_values_are_cut():
    long = "d" * 5000
    text = user_text(fields=[change("description", long, long + "x")])
    expected = "d" * (PROMPT_VALUE_MAX_CHARS - 1) + "…"
    assert f'description: "{expected}" -> "{expected}"' in text


def test_value_of_exactly_the_limit_is_kept():
    value = "d" * PROMPT_VALUE_MAX_CHARS
    text = user_text(fields=[change("description", value, "x")])
    assert f'"{value}" -> "x"' in text


def test_long_title_is_cut_too():
    first = user_text(title="T" * 1000).splitlines()[0]
    assert f"({'T' * 299}…)" in first


def test_first_160_chars_carry_the_facts():
    head = user_text()[:160]
    assert "acme-crm" in head
    assert "$39/mo" in head
    assert "$29/mo" in head


def test_system_prompt_is_first_and_user_is_last():
    messages = build_messages("acme-crm", "Acme CRM", "content", [PRICE])
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"] == SYSTEM_PROMPT
