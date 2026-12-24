from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .coverage.documents import url_host, url_key

COUNTRIES: dict[str, str] = dict(
    item.split("=", 1)
    for item in """
    ad=Andorra;ae=United Arab Emirates;af=Afghanistan;ag=Antigua and Barbuda;al=Albania;am=Armenia;ao=Angola;ar=Argentina;
    at=Austria;au=Australia;az=Azerbaijan;ba=Bosnia and Herzegovina;bb=Barbados;bd=Bangladesh;be=Belgium;bf=Burkina Faso;
    bg=Bulgaria;bh=Bahrain;bi=Burundi;bj=Benin;bn=Brunei;bo=Bolivia;br=Brazil;bs=Bahamas;bt=Bhutan;bw=Botswana;by=Belarus;
    bz=Belize;ca=Canada;cd=Democratic Republic of the Congo;cf=Central African Republic;cg=Republic of the Congo;
    ch=Switzerland;ci=Ivory Coast;cl=Chile;cm=Cameroon;cn=China;co=Colombia;cr=Costa Rica;cu=Cuba;cv=Cape Verde;cy=Cyprus;
    cz=Czech Republic;de=Germany;dj=Djibouti;dk=Denmark;dm=Dominica;do=Dominican Republic;dz=Algeria;ec=Ecuador;ee=Estonia;
    eg=Egypt;er=Eritrea;es=Spain;et=Ethiopia;fi=Finland;fj=Fiji;fm=Micronesia;fr=France;ga=Gabon;gd=Grenada;ge=Georgia;
    gh=Ghana;gm=Gambia;gn=Guinea;gq=Equatorial Guinea;gr=Greece;gt=Guatemala;gw=Guinea-Bissau;gy=Guyana;hk=Hong Kong;
    hn=Honduras;hr=Croatia;ht=Haiti;hu=Hungary;id=Indonesia;ie=Ireland;il=Israel;in=India;iq=Iraq;ir=Iran;is=Iceland;it=Italy;
    jm=Jamaica;jo=Jordan;jp=Japan;ke=Kenya;kg=Kyrgyzstan;kh=Cambodia;ki=Kiribati;km=Comoros;kn=Saint Kitts and Nevis;
    kp=North Korea;kr=South Korea;kw=Kuwait;kz=Kazakhstan;la=Laos;lb=Lebanon;lc=Saint Lucia;li=Liechtenstein;lk=Sri Lanka;
    lr=Liberia;ls=Lesotho;lt=Lithuania;lu=Luxembourg;lv=Latvia;ly=Libya;ma=Morocco;mc=Monaco;md=Moldova;me=Montenegro;
    mg=Madagascar;mh=Marshall Islands;mk=North Macedonia;ml=Mali;mm=Myanmar;mn=Mongolia;mo=Macau;mr=Mauritania;mt=Malta;
    mu=Mauritius;mv=Maldives;mw=Malawi;mx=Mexico;my=Malaysia;mz=Mozambique;na=Namibia;ne=Niger;ng=Nigeria;ni=Nicaragua;
    nl=Netherlands;no=Norway;np=Nepal;nr=Nauru;nz=New Zealand;om=Oman;pa=Panama;pe=Peru;pg=Papua New Guinea;ph=Philippines;
    pk=Pakistan;pl=Poland;ps=Palestine;pt=Portugal;pw=Palau;py=Paraguay;qa=Qatar;ro=Romania;rs=Serbia;ru=Russia;rw=Rwanda;
    sa=Saudi Arabia;sb=Solomon Islands;sc=Seychelles;sd=Sudan;se=Sweden;sg=Singapore;si=Slovenia;sk=Slovakia;sl=Sierra Leone;
    sm=San Marino;sn=Senegal;so=Somalia;sr=Suriname;ss=South Sudan;st=Sao Tome and Principe;sv=El Salvador;sy=Syria;
    sz=Eswatini;td=Chad;tg=Togo;th=Thailand;tj=Tajikistan;tl=Timor-Leste;tm=Turkmenistan;tn=Tunisia;to=Tonga;tr=Turkey;
    tt=Trinidad and Tobago;tv=Tuvalu;tw=Taiwan;tz=Tanzania;ua=Ukraine;ug=Uganda;uk=United Kingdom;us=United States;uy=Uruguay;
    uz=Uzbekistan;va=Vatican City;vc=Saint Vincent and the Grenadines;ve=Venezuela;vn=Vietnam;vu=Vanuatu;ws=Samoa;ye=Yemen;
    za=South Africa;zm=Zambia;zw=Zimbabwe
    """.replace("\n    ", "").strip().split(";")
)

_GOVERNMENT_LABELS = frozenset("gov gob gub gouv gouvernement govt gv mil gc government governo parliament police".split())
_GO_LABEL_COUNTRIES = frozenset("ci cr id jp ke kr th tz ug".split())
_LISTED = """
United States: voanews.com
United Kingdom: gov.scot gov.wales royal.uk mod.uk
Canada: canada.ca parl.ca
Russia: kremlin.ru mid.ru mil.ru duma.gov.ru tass.com tass.ru ria.ru rt.com sputniknews.com sputnikglobe.com rg.ru
China: xinhuanet.com news.cn cgtn.com cctv.com chinadaily.com.cn globaltimes.cn people.com.cn people.cn
Iran: leader.ir khamenei.ir president.ir irna.ir presstv.ir presstv.com iribnews.ir
Turkey: aa.com.tr trt.net.tr trtworld.com
Ukraine: ukrinform.net ukrinform.ua
Belarus: belta.by
Israel: idf.il
Saudi Arabia: spa.gov.sa
United Arab Emirates: wam.ae
Qatar: qna.org.qa
Azerbaijan: azertag.az
Syria: sana.sy
Cuba: granma.cu prensa-latina.cu
Venezuela: telesurtv.net telesurenglish.net
Vietnam: vietnamplus.vn
North Korea: kcna.co.jp
Germany: bund.de bundestag.de bundesregierung.de bundeswehr.de auswaertiges-amt.de bundeskanzler.de
France: elysee.fr assemblee-nationale.fr senat.fr
Switzerland: admin.ch
Netherlands: rijksoverheid.nl
Italy: quirinale.it senato.it camera.it
Spain: lamoncloa.gob.es congreso.es
Norway: regjeringen.no
Sweden: regeringen.se
Finland: valtioneuvosto.fi
Denmark: um.dk stm.dk
India: nic.in
European Union: europa.eu
"""
_SITES = {
    site: country
    for country, _, sites in (line.partition(":") for line in _LISTED.strip().splitlines())
    for site in sites.split()
}
_NOT_COUNTED = frozenset(
    """
    wikipedia.org wikimedia.org wikidata.org wiktionary.org wikisource.org mediawiki.org
    archive.org archive.today archive.is archive.ph archive.md archive.li archive.vn archive.fo webcitation.org ghostarchive.org
    worldcat.org viaf.org isni.org semanticscholar.org
    loc.gov nlm.nih.gov nal.usda.gov bl.uk nls.uk library.wales llgc.org.uk bac-lac.gc.ca lac-bac.gc.ca collectionscanada.gc.ca
    library-archives.canada.ca nla.gov.au sl.nsw.gov.au slq.qld.gov.au slsa.sa.gov.au slwa.wa.gov.au slv.vic.gov.au
    natlib.govt.nz ndl.go.jp nl.go.kr nanet.go.kr nlc.cn nlc.gov.cn ncl.edu.tw nlb.gov.sg pnm.gov.my perpusnas.go.id nlp.gov.ph
    nlt.go.th nlv.gov.vn nationallibrary.gov.in nlp.gov.pk nlb.gov.bd nlai.ir nli.org.il mkutup.gov.tr darelkotob.gov.eg kfnl.gov.sa
    rsl.ru nlr.ru nbuv.gov.ua nlu.org.ua nlb.by bn.org.pl nkp.cz snk.sk oszk.hu nationallibrary.bg nb.rs nsk.hr nlg.gr sbn.it bne.es
    bnportugal.gov.pt bnportugal.pt bnf.fr idref.fr sudoc.fr d-nb.info dnb.de onb.ac.at nb.admin.ch helveticat.ch kb.nl kbr.be bnl.lu
    nli.ie kb.dk kb.se nb.no kansalliskirjasto.fi nlib.ee lnb.lv lnb.lt bn.gov.br bn.gov.ar bibliotecanacional.gob.cl
    memoriachilena.gob.cl bibliotecanacional.gov.co bnp.gob.pe bnv.gob.ve bibna.gub.uy bnjm.cu nplg.gov.ge
    """.split()
)
_LIBRARY_LABELS = frozenset(
    "library libraries natlib nationallibrary national-library biblioteca bibliotecas bibliotecanacional bibliotheque bibliothek "
    "biblioteka perpustakaan opac".split()
)
_ARCHIVED = re.compile(r"\Ahttps?://(?:web\.archive\.org/web|archive\.(?:org/web|today|is|ph|md|li|vn|fo))/[^/]+/(?P<url>.+)\Z", re.I)
_BROKEN_SCHEME = re.compile(r"\A(https?):/+", re.I)


@dataclass(frozen=True)
class ReferenceCount:
    total: int
    by_country: list[tuple[str, int]]

    @property
    def government(self) -> int:
        return sum(count for _, count in self.by_country)


def _within(host: str) -> list[str]:
    labels = host.split(".")
    return [".".join(labels[at:]) for at in range(len(labels) - 1)]


def is_left_out(host: str) -> bool:
    return any(name in _NOT_COUNTED for name in _within(host)) or not _LIBRARY_LABELS.isdisjoint(host.split("."))


def government_of(host: str) -> str | None:
    host = host.casefold().rstrip(".")
    for name in _within(host):
        if name in _SITES:
            return _SITES[name]
    labels = host.split(".")
    if len(labels) < 2:
        return None
    if labels[-1] in ("gov", "mil"):
        return "United States"
    if labels[-1] == "kp":
        return COUNTRIES["kp"]
    country = COUNTRIES.get(labels[-1])
    if labels[-2] in _GOVERNMENT_LABELS or (labels[-2] == "go" and labels[-1] in _GO_LABEL_COUNTRIES):
        return country
    return None


def original_url(url: str) -> str:
    for _ in range(3):
        found = _ARCHIVED.match(url)
        if found is None:
            break
        inner = found["url"]
        url = _BROKEN_SCHEME.sub(r"\1://", inner) if _BROKEN_SCHEME.match(inner) else f"http://{inner}"
    return url


def count_references(links: Iterable[object]) -> ReferenceCount:
    hosts: dict[str, str] = {}
    for link in links:
        if not isinstance(link, str) or len(link) > 4096:
            continue
        url = original_url(f"https:{link}" if link.startswith("//") else link)
        try:
            web = urlsplit(url).scheme.casefold() in ("http", "https")
        except ValueError:
            continue
        host = url_host(url) if web else None
        if host is None or "." not in host or is_left_out(host):
            continue
        hosts.setdefault(url_key(url) or host, host)
    counts = Counter(country for country in map(government_of, hosts.values()) if country)
    return ReferenceCount(len(hosts), sorted(counts.items(), key=lambda item: (-item[1], item[0])))
