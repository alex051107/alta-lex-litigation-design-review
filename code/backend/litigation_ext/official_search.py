"""Litigation-only official publication and court opinion lookup engines.

Isolated outside shared ``application/tools/search.py`` so jurisdiction-specific
publication locators do not pollute the shared legal search layer.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from html import unescape
from typing import Any, Optional

from ...capabilities.search.engines.base import BaseSearchEngine
from ...capabilities.search.models import SearchResultItem
from ..permissions import litigation_api
from ..tools.results import result


class EmptyPublication(ValueError):
    pass


class SourceDiscoveryEngine(BaseSearchEngine):
    name = "SOURCE_DISCOVERY"

    def __init__(self, first_line: str):
        self.first_line = first_line

    async def search(self, query, search_type="legal", jurisdiction="", max_results=None, **kwargs):
        import httpx

        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            async def fetch(url):
                response = await client.get(url)
                if response.status_code in (401, 403):
                    raise PermissionError("Source access denied")
                return response.raise_for_status()

            try:
                doc = await litigation_api.discover(self.first_line, fetch)
            except LookupError:
                return []
        trace = f"{doc.cover_status} Article 1: PDF p. {doc.article_page}/{doc.pages}. "
        trace += "Source path: " + " -> ".join(doc.path) + f" SHA256: {doc.sha256}"
        return [SearchResultItem(title=doc.title, url=doc.path[-1], snippet=trace, source_engine=self.name,
                                 authority_tier="TIER_1", article="Article 1", issuing_body=doc.title,
                                 raw_metadata={"discovery": trace})]


class OfficialArticleEngine(BaseSearchEngine):
    """Opt-in publication lookup. Do not submit a case question to any provider."""
    name = "official"

    def __init__(self, citation: str, as_of: str):
        self.citation, self.as_of = citation, as_of

    async def search(self, query, search_type="legal", jurisdiction="", max_results=None, **kwargs):
        import httpx

        day = date.fromisoformat(self.as_of)
        if day > datetime.now(timezone.utc).date():
            raise ValueError("future publication")
        if jurisdiction in ("HK", "Hong Kong", "Hong Kong SAR", "香港", "中国香港", "中國香港"):
            from .hk_legislation import lookup
            return await lookup(self.citation, day)
        if jurisdiction in ("PRC", "CN", "Mainland China", "中国内地", "内地", "中华人民共和国"):
            from .mainland_legislation import lookup
            return await lookup(self.citation, day)
        if index := litigation_api.govinfo_link(self.citation, jurisdiction):
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                response = await client.get(index)
            if response.status_code in (401, 403):
                raise PermissionError("permission denied")
            if response.status_code != 302:
                raise FileNotFoundError("no publication identifier")
            section = litigation_api.govinfo_chapter(self.citation, response.headers.get("location", ""))
            return [SearchResultItem(title=section, url=index, source_engine=self.name,
                                     authority_tier="TIER_1", issuing_body="U.S. Government Publishing Office")]
        url, parse = litigation_api.locator(self.citation, jurisdiction, day)
        headers = {"Accept": "application/xml"} if url.startswith("https://www.boe.es/") else {}
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            response = await client.get(url, headers=headers)
        if response.status_code in (401, 403):
            raise PermissionError("permission denied")
        if response.status_code == 404:
            raise FileNotFoundError("article not found")
        response.raise_for_status()
        page = response.text
        body = re.search(r"<body(?:\s[^>]*)?>(.*?)</body>", page, re.I | re.S)
        if not unescape(re.sub(r"<[^>]*>", " ", body[1] if body else page)).strip():
            raise EmptyPublication("no publication text")
        if response.status_code != 200:
            raise ValueError("publisher did not supply an article")
        item = parse(response.content, self.citation, day)
        if not item.text.strip() or len(item.text) > 8000:
            raise ValueError("unsupported provision length")
        tier, note = "TIER_1", item.note
        if item.language == "es":
            tier = "TIER_2"
            if item.amendment:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                    gazette = await client.get(item.amendment)
                gazette.raise_for_status()
                if gazette.status_code == 200 and item.gazette_matches(gazette.text):
                    tier, note, url = "TIER_1", f"Publication matched. Check transitions. Version index: {url}", item.amendment
        return [SearchResultItem(title=f"{item.law} {item.article}", url=url, snippet=item.text,
                                 original_text=item.text, statute_version_date=item.version.isoformat(),
                                 authority_checked_at=None,
                                 source_engine=self.name, authority_tier=tier, law_name=item.law,
                                 article=item.article, issuing_body=item.publisher,
                                 effective_date=item.effective.isoformat() if item.effective else None,
                                 raw_metadata={"language": item.language, "validity": note})]


def resolve_extension_engines(
    requested: Any,
    query: str,
    args: dict[str, Any],
    *,
    cases: bool,
    enabled: bool,
) -> Optional[dict[str, BaseSearchEngine]]:
    """Return litigation-only search engines when explicitly requested, else None."""
    if cases or not enabled:
        return None
    if requested in ("SOURCE_DISCOVERY", ["SOURCE_DISCOVERY"]):
        return {"SOURCE_DISCOVERY": SourceDiscoveryEngine(query.splitlines()[0].strip())}
    if requested in ("official", ["official"]):
        fields = args.get("research_request") or {}
        return {"official": OfficialArticleEngine(query.splitlines()[0].strip(), fields.get("as_of", ""))}
    return None


def official_opinion(page: Any, *, enabled: bool) -> dict:
    """One free publisher request for a validated file number. No search text is forwarded."""
    import httpx

    if not enabled:
        return result("法院检索未启用。", data={"code": "search_not_configured"}, is_error=True)
    try:
        response = httpx.get(page.url, timeout=15.0, follow_redirects=False)
        if response.status_code in (401, 403):
            raise PermissionError("permission denied")
        if response.status_code != 200 or not response.content:
            return result("未取得法院原件。", data={"code": "empty_publication"}, is_error=True)
        text, part = page.read(response.content)
    except httpx.TimeoutException as exc:
        raise TimeoutError from exc
    except (httpx.HTTPError, ValueError, RuntimeError):
        return result("法院、日期、文件编号或页码未能核实。", data={"code": "opinion_unconfirmed"}, is_error=True)
    citation = f"6th Cir. {page.file}, p. {page.page}"
    note = f"判决第 {page.page} 页为{part}。尚未核查后续判例。"
    if part != "法院意见":
        note += "不能作为法院多数意见引用。"
    source = {
        "title": citation,
        "article": citation,
        "engine": "official",
        "authorityTier": "TIER_1",
        "issuingBody": "U.S. Court of Appeals for the Sixth Circuit",
        "url": page.url,
        "language": "en",
        "original_text": text,
        "validity": note,
        "version": f"{page.issued} · {citation} · {part}",
        "effectiveDate": page.issued.isoformat(),
    }
    return result(note, data={"results": [source], "costUsd": 0.0, "engines": {"official": {"status": "success", "count": 1}}})
