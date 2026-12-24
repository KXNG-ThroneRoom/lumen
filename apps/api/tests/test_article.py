from __future__ import annotations

import hashlib
import time
import unicodedata
from pathlib import Path

import pytest

from app.article import ArticleExtractionError, ExtractedArticle, _keeping_linked_words, extract_article

FIXTURES = Path(__file__).parent / "fixtures" / "articles"


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_jsonld_article():
    art = extract_article(load("jsonld_article.html"))
    assert isinstance(art, ExtractedArticle)
    assert art.title == "Harbor council approves new ferry timetable"
    assert art.authors == ["Marta Okonkwo"]
    assert art.published_at == "2026-03-14T09:30:00+01:00"
    assert art.site_name == "The Brindle Ledger"  # JSON-LD beats og:site_name
    assert art.language == "en"
    assert art.canonical_url == "https://www.brindleledger.example/news/ferry-timetable"
    assert art.extractor == "trafilatura"
    assert art.extractor_version
    assert art.warnings == []
    paragraphs = art.text.split("\n\n")
    assert (
        "The Brindle Harbor council voted 7-2 on Thursday to adopt a revised ferry timetable "
        "that adds six weekday crossings between Brindle Quay and Salt Point"
    ) in art.text
    assert 'said the new schedule "reflects what riders told us in three public meetings"' in art.text
    assert "Ticket prices will not change this year" in paragraphs[-1]
    assert "Copyright Brindle Ledger" not in art.text
    assert art.word_count == len(art.text.split())


def test_meta_tags_only():
    art = extract_article(load("meta_only_article.html"))
    assert art.title == "Library extends opening hours across the valley"
    assert art.authors == ["Priya Anand"]
    assert art.published_at == "2026-02-02T08:15:00Z"
    assert art.site_name == "Corvane Daily"
    assert art.canonical_url == "https://corvane.example/library-hours"
    assert art.language == "en-GB"
    assert "reversing a cut made three years ago." in art.text
    assert "quiet study rooms would be bookable online for the first time." in art.text


def test_graph_jsonld_multiple_authors():
    art = extract_article(load("graph_multi_author.html"))
    assert art.authors == ["Tomasz Wrenfield", "Aisha Delacroix-Bunn"]
    assert art.title == "Grain exports rise as rail backlog clears"
    assert art.published_at == "2026-05-20"
    assert art.site_name == "Eastmere Courier"
    assert '"We cleared more cargo in ten days than in the previous two months," said depot manager Lena Hartigan.' in art.text


def test_jsonld_author_as_string_and_list():
    html = (
        '<html lang="en"><head><script type="application/ld+json">'
        '{"@type":"NewsArticle","headline":"H","author":"Ann Lee"}'
        "</script></head><body><article><p>"
        + " ".join(["word"] * 100)
        + "</p></article></body></html>"
    )
    assert extract_article(html).authors == ["Ann Lee"]
    html2 = html.replace('"author":"Ann Lee"', '"author":["Ann Lee",{"name":"Bo Ng"}]')
    assert extract_article(html2).authors == ["Ann Lee", "Bo Ng"]


def test_invalid_jsonld_is_ignored():
    html = (
        '<html><head><script type="application/ld+json">{not json</script>'
        '<meta property="og:site_name" content="Odd Gazette"></head><body><article><p>'
        + " ".join(["word"] * 100)
        + "</p></article></body></html>"
    )
    art = extract_article(html)
    assert art.site_name == "Odd Gazette"


def test_noise_removed():
    art = extract_article(load("noisy_page.html"))
    for noise in ("NAVMENU", "SIDEBAR", "RELATED", "NEWSLETTER", "FOOTER", "Most read"):
        assert noise not in art.text
    assert "Repairs to the Old Quillon bridge were completed two weeks ahead of schedule" in art.text
    assert "has set aside funds for a pedestrian lighting upgrade planned for later this year." in art.text


def test_noisy_page_metadata_sources_and_warnings():
    art = extract_article(load("noisy_page.html"))
    assert art.published_at is None
    assert "No publication date found" in art.warnings
    assert art.metadata_sources["site_name"] == "meta_tag"
    assert art.metadata_sources["title"] == "extractor"
    assert "published_at" not in art.metadata_sources
    assert "canonical_url" not in art.metadata_sources


def test_metadata_sources_values():
    allowed = {"json_ld", "meta_tag", "extractor"}
    for name in ("jsonld_article.html", "meta_only_article.html", "graph_multi_author.html", "noisy_page.html"):
        assert set(extract_article(load(name)).metadata_sources.values()) <= allowed
    ld = extract_article(load("jsonld_article.html")).metadata_sources
    assert ld["title"] == ld["authors"] == ld["published_at"] == ld["site_name"] == "json_ld"
    assert ld["canonical_url"] == "meta_tag"
    meta = extract_article(load("meta_only_article.html")).metadata_sources
    assert meta["title"] == meta["authors"] == meta["published_at"] == "meta_tag"


def test_too_short_teaser():
    with pytest.raises(ArticleExtractionError) as err:
        extract_article(load("teaser_page.html"))
    assert err.value.code == "too_short"
    assert "paste" in err.value.message.lower()
    assert "paywall" in err.value.message.lower()


def test_paywall_warning_when_not_raising():
    art = extract_article(load("teaser_page.html"), min_words=20)
    assert any("paywall" in w.lower() for w in art.warnings)


def test_no_paywall_warning_on_normal_article():
    art = extract_article(load("jsonld_article.html"))
    assert not any("paywall" in w.lower() for w in art.warnings)


@pytest.mark.parametrize("payload", [b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", b"", b"just plain words, no markup here", b'{"a": 1}'])
def test_not_html(payload):
    with pytest.raises(ArticleExtractionError) as err:
        extract_article(payload)
    assert err.value.code == "not_html"


def test_no_main_text():
    with pytest.raises(ArticleExtractionError) as err:
        extract_article("<html><head><title>x</title></head><body><div></div></body></html>")
    assert err.value.code == "no_main_text"


def test_determinism():
    data = load("jsonld_article.html")
    a, b = extract_article(data), extract_article(data)
    assert a.text == b.text
    assert a.text_sha256 == b.text_sha256 == hashlib.sha256(a.text.encode("utf-8")).hexdigest()
    assert extract_article(data.decode("utf-8")).text_sha256 == a.text_sha256


def test_text_normalization():
    art = extract_article(load("jsonld_article.html"))
    assert art.text == unicodedata.normalize("NFC", art.text)
    for para in art.text.split("\n\n"):
        assert para and para == para.strip()
        assert "  " not in para and "\t" not in para and "\n" not in para


def test_collapses_spaces_and_tabs():
    body = "Alpha   beta\t\tgamma " + " ".join(["delta"] * 100)
    art = extract_article(f"<html><body><article><p>{body}</p></article></body></html>")
    assert art.text.startswith("Alpha beta gamma delta")


def test_unicode_preserved_exactly():
    filler = " ".join(["plain"] * 90)
    para1 = "Zoë Brontë-Nuñez said “the café is closed” and Søren Ångström replied ‘maybe’ — then left."
    html = (
        '<html lang="en"><head><meta charset="utf-8"></head><body><article>'
        f"<p>{para1}</p><p>{filler}.</p></article></body></html>"
    )
    art = extract_article(html.encode("utf-8"))
    assert para1 in art.text
    # decomposed input is normalized to NFC
    decomposed = html.replace("Zoë", unicodedata.normalize("NFD", "Zoë"))
    assert extract_article(decomposed).text_sha256 == art.text_sha256


def test_bytes_with_latin1_charset():
    filler = " ".join(["plain"] * 90)
    html = (
        "<html><head></head><body><article><p>José Müller visited the café in Zürich.</p>"
        f"<p>{filler}.</p></article></body></html>"
    )
    raw = html.encode("latin-1")
    art = extract_article(raw, charset="latin-1")
    assert "José Müller visited the café in Zürich." in art.text


def test_bad_bytes_and_bad_charset_do_not_crash():
    filler = " ".join(["plain"] * 90)
    raw = b"<html><body><article><p>Bad byte \xff\xfe here. " + filler.encode() + b"</p></article></body></html>"
    assert "Bad byte" in extract_article(raw).text
    assert "Bad byte" in extract_article(raw, charset="no-such-charset").text


def test_model_forbids_extra():
    art = extract_article(load("jsonld_article.html"))
    with pytest.raises(Exception):
        ExtractedArticle(**{**art.model_dump(), "surprise": 1})


def test_linked_words_inside_a_sentence_are_kept():
    def link(words: str) -> str:
        return f'<span class="link"><a href="https://news.example.com/more">{words}</a></span>'

    paragraphs = [
        f"The President on Wednesday signed the&nbsp;{link('farm bill')}, the legislation that supports farmers and ranchers.",
        f"{link('CBS News')} was first to report that the president would sign the legislation on Wednesday.",
        f"But the war and his tariffs have&nbsp;{link('resulted in higher')}&nbsp;fertilizer, fuel and supply prices.",
        f"Related: {link('A headline for another story that was published earlier')}",
        link("A second headline that stands alone on its own line"),
        " ".join(["The bill sets farm and nutrition policy for five years at a time."] * 8),
    ]
    body = "".join(f"<p>{item}</p>" for item in paragraphs)
    text = extract_article(f"<html><body><article><h1>Farm bill signed</h1>{body}</article></body></html>").text

    assert "signed the farm bill, the legislation" in text
    assert "CBS News was first to report" in text
    assert "tariffs have resulted in higher fertilizer" in text
    assert "another story" not in text and "stands alone" not in text


def _farm_page(sentence: str) -> str:
    filler = " ".join(["The bill sets farm and nutrition policy for five years at a time."] * 8)
    return f"<html><body><article><h1>Farm bill signed</h1><p>{sentence}</p><p>{filler}</p></article></body></html>"


@pytest.mark.parametrize(
    "wrapper",
    [
        '<span class="link" style="display:none"><a href="#">SECRET</a></span>',
        '<span class="link" style="DISPLAY : NONE ;border:0"><a href="#">SECRET</a></span>',
        '<span class="link" style="visibility: hidden"><a href="#">SECRET</a></span>',
        '<span class="link" style="opacity:0"><a href="#">SECRET</a></span>',
        '<span class="link" style="font-size:0px"><a href="#">SECRET</a></span>',
        '<span class="link" aria-hidden="true"><a href="#">SECRET</a></span>',
        '<span class="link" hidden><a href="#">SECRET</a></span>',
        '<span class="link sr-only"><a href="#">SECRET</a></span>',
        '<span class="link d-none"><a href="#">SECRET</a></span>',
        '<a href="#">gone <span class="link" hidden>SECRET</span> forward</a>',
        '<span class="link"><a href="#">gone <span hidden>SECRET</span></a></span>',
        '<span class="link"><a href="#" style="display:none">SECRET</a></span>',
        '<span class="link"><a href="#" class="visually-hidden">SECRET</a></span>',
        '<span hidden><span class="link"><a href="#">SECRET</a></span></span>',
        '<span class="hidden"><b><span class="link"><a href="#">SECRET</a></span></b></span>',
        '<span class="link"><template><a href="#">SECRET</a></template></span>',
    ],
)
def test_keeping_linked_words_never_brings_in_hidden_text(wrapper):
    text = extract_article(_farm_page(f"The talks between the two sides have {wrapper} gone forward slowly.")).text

    assert "SECRET" not in text


@pytest.mark.parametrize(
    "sentence",
    [
        '<span class="link"><a href="#">Related: A different story headline</a></span> The committee met on Tuesday.',
        'The committee met on Tuesday. <span class="link"><a href="#">A different story headline</a></span>',
        'Related: <span class="link"><a href="#">A different story headline</a></span>',
    ],
)
def test_a_headline_beside_a_sentence_is_not_joined_to_it(sentence):
    assert "different story" not in extract_article(_farm_page(sentence)).text


def test_a_huge_paragraph_of_linked_words_is_prepared_in_linear_time():
    wrappers = "".join(f'word <span class="link"><a href="#">linked{n}</a></span> and ' for n in range(20000))
    page = _farm_page(wrappers)

    started = time.perf_counter()
    prepared = _keeping_linked_words(page)

    assert time.perf_counter() - started < 3
    assert len(prepared.xpath("//span[@class='link']")) == 0
