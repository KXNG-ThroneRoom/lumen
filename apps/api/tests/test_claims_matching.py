from __future__ import annotations

import random

import pytest

from app.claims.matching import (
    locate_quote,
    paragraph_spans,
    sentence_containing,
    sentence_spans,
    spans_multiple_sentences,
    tolerant_normalize,
)

TEXT = (
    "The council approved the budget on Tuesday. It includes $4.2 million for road repairs.\n\n"
    "“We cleared more cargo in ten days than in the previous two months,” said Lena Hartigan.\n\n"
    "The plan covers 2019–2020 and the mayor’s office said it is “on track”.\n\n"
    "The council approved the budget on Tuesday. Critics disagreed."
)


def _slice(text, quote, hint=None):
    hit = locate_quote(text, quote, hint_paragraph=hint)
    return None if hit is None else text[hit[0] : hit[1]]


def test_exact_match_returns_original_offsets():
    quote = "It includes $4.2 million for road repairs."
    start, end = locate_quote(TEXT, quote, hint_paragraph=1)
    assert TEXT[start:end] == quote
    assert start == TEXT.index(quote)


def test_repeated_quote_prefers_hinted_paragraph():
    quote = "The council approved the budget on Tuesday."
    first = locate_quote(TEXT, quote, hint_paragraph=None)
    hinted = locate_quote(TEXT, quote, hint_paragraph=4)
    assert first[0] == 0
    assert hinted[0] == TEXT.rindex(quote)
    assert locate_quote(TEXT, quote, hint_paragraph=2) == first  # hint without a match there: first wins


@pytest.mark.parametrize(
    "quote, expected",
    [
        # straight quotes for curly ones
        (
            '"We cleared more cargo in ten days than in the previous two months," said Lena Hartigan.',
            "“We cleared more cargo in ten days than in the previous two months,” said Lena Hartigan.",
        ),
        # straight apostrophe, plain space for no-break space
        ("the mayor's office said it is", "the mayor’s office said it is"),
        # hyphen for en dash
        ("The plan covers 2019-2020", "The plan covers 2019–2020"),
        # em dash for en dash
        ("The plan covers 2019—2020", "The plan covers 2019–2020"),
        # runs of whitespace
        ("It  includes $4.2\tmillion   for road repairs.", "It includes $4.2 million for road repairs."),
        # leading/trailing whitespace
        ("   Critics disagreed.\n", "Critics disagreed."),
        # enclosing quotation marks added by the model
        ('"It includes $4.2 million for road repairs."', "It includes $4.2 million for road repairs."),
        ("‘Critics disagreed.’", "Critics disagreed."),
    ],
)
def test_tolerated_typographic_differences(quote, expected):
    assert _slice(TEXT, quote) == expected


@pytest.mark.parametrize(
    "quote",
    [
        "It includes $4.3 million for road repairs.",  # changed number
        "It includes $4.2 billion for road repairs.",  # changed word
        "It includes $4.2 million for repairs.",  # dropped word
        "It includes ... for road repairs.",  # ellipsis
        "It includes … for road repairs.",  # unicode ellipsis
        "it includes $4.2 million for road repairs.",  # changed case
        "IT INCLUDES $4.2 MILLION FOR ROAD REPAIRS.",  # changed case of whole words
        "for road repairs.\n\n“We cleared more cargo",  # crosses a paragraph break (exact)
        "for road repairs. “We cleared more cargo",  # crosses a paragraph break (tolerant)
        "for road repairs.\n \n\"We cleared more cargo",
        "",
        "   ",
    ],
)
def test_must_not_match(quote):
    assert locate_quote(TEXT, quote, hint_paragraph=None) is None


def test_offsets_with_accents_and_emoji():
    text = "Intro paragraph.\n\nZoë and José \U0001f600 said the café “reopens” in Málaga \U0001f468‍\U0001f469‍\U0001f467 today."
    quote = 'the café "reopens" in Málaga \U0001f468‍\U0001f469‍\U0001f467 today.'
    start, end = locate_quote(text, quote, hint_paragraph=2)
    assert text[start:end] == 'the café “reopens” in Málaga \U0001f468‍\U0001f469‍\U0001f467 today.'
    assert start == text.index("the caf")
    assert end == len(text)
    # The quote is also found when the model writes the decomposed form of an accent.
    decomposed = "Zoë and José"
    assert _slice(text, decomposed) == "Zoë and José"


def test_never_cuts_through_a_combining_sequence():
    text = "A family \U0001f468‍\U0001f469‍\U0001f467 arrived. The café opened."
    assert locate_quote(text, "A family \U0001f468", hint_paragraph=None) is None
    assert locate_quote(text, "The cafe", hint_paragraph=None) is None  # would split e + combining acute
    assert _slice(text, "The café opened.") == "The café opened."


def test_soft_hyphen_and_zero_width_space_in_article_are_ignored():
    text = "The re­port was pub​lished on Monday."
    assert _slice(text, "The report was published on Monday.") == text


def test_paragraph_spans():
    spans = paragraph_spans(TEXT)
    assert len(spans) == 4
    assert TEXT[spans[1][0] : spans[1][1]].startswith("“We cleared")


_VARIANTS = {
    "'": ["'", "’", "‘"],
    '"': ['"', "“", "”"],
    "-": ["-", "–", "—"],
    " ": [" ", " ", "  ", " "],
}


def test_property_returned_slice_equals_quote_under_tolerant_normalization():
    rng = random.Random(1234)
    words = ["the", "Mayor's", "été", "2,400", "rate-cut", '"yes"', "\U0001f30d", "Zürich", "said"]
    for _ in range(300):
        paras = []
        for _ in range(rng.randint(1, 4)):
            tokens = [rng.choice(words) for _ in range(rng.randint(3, 12))]
            paras.append(" ".join(tokens))
        text = "\n\n".join(paras)
        p = rng.randrange(len(paras))
        tokens = paras[p].split(" ")
        i = rng.randrange(len(tokens))
        j = rng.randint(i + 1, len(tokens))
        original = " ".join(tokens[i:j])
        # Model-style typographic mutation of the true span.
        mutated = "".join(rng.choice(_VARIANTS.get(ch, [ch])) for ch in original)
        hit = locate_quote(text, mutated, hint_paragraph=p + 1)
        assert hit is not None, (text, mutated)
        found = text[hit[0] : hit[1]]
        assert tolerant_normalize(found) == tolerant_normalize(mutated)
        assert "\n\n" not in found
        assert found in paras[p] or any(found in q for q in paras)


@pytest.mark.parametrize(
    "quote",
    [
        "Mr. Smith and Dr. Jones met Mrs. Lee at St. Mary's.",
        "The U.S. and the U.K. signed the deal on Jan. 5.",
        "Rates rose 4.2 percent in No. 10 Street.",
        "Acme Inc. said profits fell.",
        "Some costs, e.g. fuel, i.e. diesel, rose.",
        "J. K. Rowling spoke at 9 a.m. Tuesday.",
        "The minister said the bridge is safe.",
        "the recovery may be temporary",
        '"Why now?" she asked.',
        "Sales fell. ",
    ],
)
def test_single_sentence(quote):
    assert spans_multiple_sentences(quote) is False


@pytest.mark.parametrize(
    "quote",
    [
        "The minister said the bridge is safe. It will close in March.",
        "Sales fell! Shares dropped.",
        "Is it safe? Officials say yes.",
        "\u201cWe are ready.\u201d The vote is Friday.",
        "Prices rose 4%. 2025 was worse.",
    ],
)
def test_multiple_sentences(quote):
    assert spans_multiple_sentences(quote) is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The Orrin seat went to Party A. Sweepers were clearing up.", ["The Orrin seat went to Party A.", "Sweepers were clearing up."]),
        ("Seats went to Parties A and B. Rain fell.", ["Seats went to Parties A and B.", "Rain fell."]),
        ("They chose plan B. Rain fell.", ["They chose plan B.", "Rain fell."]),
        ("John F. Kennedy met Harry S. Truman.", ["John F. Kennedy met Harry S. Truman."]),
        ("The bank J. P. Morgan opened.", ["The bank J. P. Morgan opened."]),
        ("The firm A. Schulman closed.", ["The firm A. Schulman closed."]),
        ("Party leader A. Ruiz spoke.", ["Party leader A. Ruiz spoke."]),
    ],
)
def test_a_lettered_name_ends_a_sentence_and_an_initial_does_not(text, expected):
    assert [text[start:end] for start, end in sentence_spans(text)] == expected
    assert spans_multiple_sentences(text) is (len(expected) > 1)
    assert sentence_containing(text, 0, 5) == expected[0]
