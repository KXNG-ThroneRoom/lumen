from __future__ import annotations

from courlan import extract_domain

from .documents import CoverageDocument, url_host

PUBLISHER_ADDRESSES = {
    "abcnews.go.com": "abcnews.com",
    "bbc.co.uk": "bbc.com",
}
LINK_SHORTENERS = (
    "bit.ly", "buff.ly", "dlvr.it", "goo.gl", "is.gd", "lnkd.in", "ow.ly", "t.co", "tinyurl.com", "trib.al",
)
TENANT_HOSTS = (
    "beehiiv.com", "blogspot.com", "ghost.io", "github.io", "gitlab.io", "medium.com", "netlify.app", "pages.dev",
    "substack.com", "tumblr.com", "vercel.app", "weebly.com", "wixsite.com", "wordpress.com",
)
SHARED_HOSTS = (
    "allafrica.com", "ampproject.org", "aol.com", "apple.news", "archive.is", "archive.org", "archive.ph",
    "archive.today", "arxiv.org", "biorxiv.org", "bsky.app", "businesswire.com", "docs.google.com", "doi.org",
    "drive.google.com", "facebook.com", "flipboard.com", "github.com", "globenewswire.com", "ground.news",
    "instagram.com", "linkedin.com", "medrxiv.org", "msn.com", "ncbi.nlm.nih.gov", "news.google.com",
    "newsbreak.com", "prnewswire.com", "reddit.com", "researchgate.net", "scribd.com", "sites.google.com",
    "smartnews.com", "ssrn.com", "t.me", "threads.com", "threads.net", "tiktok.com", "truthsocial.com",
    "twitter.com", "x.com", "yahoo.com", "youtube.com",
)


def _within(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def publisher_domain(host: str | None) -> str | None:
    if host is None or host in TENANT_HOSTS or _within(host, (*SHARED_HOSTS, *LINK_SHORTENERS)):
        return None
    if _within(host, TENANT_HOSTS):
        return host
    host = PUBLISHER_ADDRESSES.get(host, host)
    domain = extract_domain(f"https://{host}/") or host
    return PUBLISHER_ADDRESSES.get(domain, domain)


def publisher_host(document: CoverageDocument) -> str | None:
    return document.host or next((host for url in document.other_urls if (host := url_host(url))), None)


def _site(document: CoverageDocument) -> str:
    return " ".join((document.site_name or "").casefold().split()).removeprefix("the ")


def shared_publisher(left: CoverageDocument, right: CoverageDocument) -> str | None:
    left_host, right_host = publisher_host(left), publisher_host(right)
    domain = publisher_domain(left_host)
    if domain is None or domain != publisher_domain(right_host):
        return None
    if left_host == right_host or (_site(left) and _site(left) == _site(right)):
        return domain
    return None
