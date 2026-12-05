#!/usr/bin/env python3
"""
Build publications.json for the Edinburgh Cancer Informatics publications page.

Source of truth: a vetted Zotero group collection (the allowlist).
Enrichment: OpenAlex, by DOI, for live citation counts and open-access links.

The page never calls an API. It reads the committed publications.json.

Environment variables (set as GitHub Actions secrets / env):
  ZOTERO_GROUP_ID      e.g. 4536042            (public, in the group URL)
  ZOTERO_COLLECTION_ID e.g. X3G67CXM           (the collection key)
  ZOTERO_API_KEY       optional for a public group; required if private
  OPENALEX_MAILTO      your email, for the OpenAlex polite pool
  OPENALEX_API_KEY     optional but recommended; without it OpenAlex charges
                       requests to a small daily budget shared by everyone on
                       the runner's IP address, which is often already spent
"""

import difflib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ZOTERO_GROUP_ID = os.environ.get("ZOTERO_GROUP_ID", "4536042")
ZOTERO_COLLECTION_ID = os.environ.get("ZOTERO_COLLECTION_ID", "X3G67CXM")
ZOTERO_API_KEY = os.environ.get("ZOTERO_API_KEY", "").strip()
OPENALEX_MAILTO = os.environ.get("OPENALEX_MAILTO", "").strip()
OPENALEX_API_KEY = os.environ.get("OPENALEX_API_KEY", "").strip()

ZOTERO_BASE = "https://api.zotero.org"
OPENALEX_BASE = "https://api.openalex.org"
USER_AGENT = "eci-publications-builder/1.0 (mailto:%s)" % (OPENALEX_MAILTO or "unknown")

# Title-match fallback tuning (used only for items with no DOI in Zotero).
TITLE_MATCH_THRESHOLD = 0.92   # min normalised-title similarity to accept
TITLE_YEAR_TOLERANCE = 1       # allowed year gap when the Zotero item has a year


class OpenAlexBudgetExhausted(RuntimeError):
    """OpenAlex refused the request because the daily budget is spent.

    Backoff cannot help with this, unlike an ordinary 429 rate limit.
    """


def with_openalex_key(url):
    """Add the OpenAlex API key to an OpenAlex URL, if one is configured."""
    if not OPENALEX_API_KEY or not url.startswith(OPENALEX_BASE):
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}api_key={urllib.parse.quote(OPENALEX_API_KEY)}"


def get_json(url, headers=None, retries=4):
    req = urllib.request.Request(with_openalex_key(url), headers=headers or {})
    req.add_header("User-Agent", USER_AGENT)
    host = urllib.parse.urlsplit(url).netloc  # log the host only, never the key
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8")), resp.headers
        except urllib.error.HTTPError as e:
            body = ""
            if e.code in (401, 403, 429):
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    body = ""
            if e.code == 429 and ("budget" in body.lower() or "prepaid" in body.lower()):
                raise OpenAlexBudgetExhausted(
                    f"429 from {host}: {body.strip()[:300]}") from None
            if e.code in (429, 500, 502, 503) and attempt < retries - 1:
                time.sleep(2 ** attempt * 2)  # 2, 4, 8 s
                continue
            raise RuntimeError(
                f"HTTP {e.code} from {host}: {body.strip()[:300]}") from None


def fetch_zotero_collection_items():
    """Page through every top-level item in the vetted collection."""
    headers = {"Zotero-API-Version": "3"}
    if ZOTERO_API_KEY:
        headers["Authorization"] = "Bearer " + ZOTERO_API_KEY

    items = []
    start = 0
    limit = 100
    library_version = None
    while True:
        url = (
            f"{ZOTERO_BASE}/groups/{ZOTERO_GROUP_ID}"
            f"/collections/{ZOTERO_COLLECTION_ID}/items/top"
            f"?format=json&limit={limit}&start={start}"
        )
        batch, resp_headers = get_json(url, headers)
        if library_version is None:
            library_version = resp_headers.get("Last-Modified-Version")
        if not batch:
            break
        items.extend(batch)
        start += limit
        if len(batch) < limit:
            break
        time.sleep(0.2)
    return items, library_version


def normalise_doi(raw):
    if not raw:
        return None
    doi = raw.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi or None


def extract_from_zotero(item):
    d = item.get("data", {})
    authors = []
    for c in d.get("creators", []):
        if c.get("creatorType") not in (None, "author"):
            continue
        family = (c.get("lastName") or c.get("name") or "").strip()
        given = (c.get("firstName") or "").strip()
        if family or given:
            authors.append({"family": family, "given": given})
    doi = normalise_doi(d.get("DOI"))
    return {
        "zotero_key": d.get("key"),
        "item_type": d.get("itemType"),
        "title": d.get("title", "").strip(),
        "authors": authors,
        "year": (d.get("date") or "")[:4] if (d.get("date") or "")[:4].isdigit() else None,
        "venue": d.get("publicationTitle") or d.get("bookTitle") or d.get("publisher") or "",
        "volume": (d.get("volume") or "").strip(),
        "issue": (d.get("issue") or "").strip(),
        "pages": (d.get("pages") or "").strip(),
        "doi": doi,
        "url": d.get("url") or (f"https://doi.org/{doi}" if doi else ""),
    }


def chunked(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def enrich_from_openalex(dois):
    """Batch-query OpenAlex by DOI. Returns {doi: enrichment}."""
    out = {}
    mailto = ("&mailto=" + urllib.parse.quote(OPENALEX_MAILTO)) if OPENALEX_MAILTO else ""
    for batch in chunked(dois, 50):  # docs allow up to 100; 50 is comfortable
        pipe = "|".join(batch)
        url = (
            f"{OPENALEX_BASE}/works"
            f"?filter=doi:{urllib.parse.quote(pipe, safe='|/:')}"
            f"&per-page=100&select=doi,display_name,publication_year,cited_by_count,"
            f"open_access,primary_location,type,biblio{mailto}"
        )
        data, _ = get_json(url)
        for w in data.get("results", []):
            doi = normalise_doi(w.get("doi"))
            if not doi:
                continue
            oa = w.get("open_access") or {}
            loc = w.get("primary_location") or {}
            src = (loc.get("source") or {}) if loc else {}
            bib = w.get("biblio") or {}
            fp, lp = bib.get("first_page"), bib.get("last_page")
            pages = f"{fp}\u2013{lp}" if fp and lp else (fp or lp or "")
            out[doi] = {
                "openalex_year": w.get("publication_year"),
                "cited_by_count": w.get("cited_by_count", 0),
                "is_oa": bool(oa.get("is_oa")),
                "oa_url": oa.get("oa_url"),
                "openalex_venue": src.get("display_name"),
                "openalex_type": w.get("type"),
                "biblio_volume": bib.get("volume") or "",
                "biblio_issue": bib.get("issue") or "",
                "biblio_pages": pages,
            }
        time.sleep(0.2)
    return out


def normalise_title(s):
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def openalex_doi_by_title(title, year):
    """Return (doi, score) only when one OpenAlex result confidently matches.

    Confident means: best normalised-title similarity >= threshold, the year
    agrees within tolerance (when known), and no second result with a different
    DOI also clears the threshold (avoids the preprint/published ambiguity).
    """
    if not title:
        return None, None
    mailto = ("&mailto=" + urllib.parse.quote(OPENALEX_MAILTO)) if OPENALEX_MAILTO else ""
    q = urllib.parse.quote(title)
    url = (f"{OPENALEX_BASE}/works?filter=title.search:{q}"
           f"&select=doi,display_name,publication_year&per-page=5{mailto}")
    try:
        data, _ = get_json(url)
    except Exception:
        return None, None

    target = normalise_title(title)
    scored = []
    for w in data.get("results", []):
        doi = normalise_doi(w.get("doi"))
        if not doi:
            continue
        score = difflib.SequenceMatcher(None, target, normalise_title(w.get("display_name"))).ratio()
        scored.append((score, doi, w.get("publication_year")))
    if not scored:
        return None, None

    scored.sort(reverse=True)
    best_score, best_doi, best_year = scored[0]
    if best_score < TITLE_MATCH_THRESHOLD:
        return None, None
    if year and best_year and abs(int(year) - int(best_year)) > TITLE_YEAR_TOLERANCE:
        return None, None
    for s, d, _ in scored[1:]:
        if s >= TITLE_MATCH_THRESHOLD and d != best_doi:
            return None, None  # ambiguous
    return best_doi, round(best_score, 3)


def backfill_missing_dois(records):
    """For records with no DOI, try a confident OpenAlex title match. Mutates in place."""
    backfilled = 0
    for r in records:
        if r["doi"]:
            r["doi_source"] = "zotero"
            continue
        doi, score = openalex_doi_by_title(r["title"], r["year"])
        time.sleep(0.2)
        if doi:
            r["doi"] = doi
            r["doi_source"] = "openalex-title-match"
            r["title_match_score"] = score
            backfilled += 1
        else:
            r["doi_source"] = None
    return backfilled


def build():
    items, library_version = fetch_zotero_collection_items()
    records = [extract_from_zotero(i) for i in items]
    records = [r for r in records if r["item_type"] not in ("note", "attachment")]

    backfilled = backfill_missing_dois(records)

    dois = [r["doi"] for r in records if r["doi"]]
    enrichment = enrich_from_openalex(dois) if dois else {}

    for r in records:
        e = enrichment.get(r["doi"], {}) if r["doi"] else {}
        r["cited_by_count"] = e.get("cited_by_count")
        r["is_oa"] = e.get("is_oa", False)
        r["oa_url"] = e.get("oa_url")
        if not r["year"] and e.get("openalex_year"):
            r["year"] = str(e["openalex_year"])
        if not r["venue"] and e.get("openalex_venue"):
            r["venue"] = e["openalex_venue"]
        if not r["volume"] and e.get("biblio_volume"):
            r["volume"] = str(e["biblio_volume"])
        if not r["issue"] and e.get("biblio_issue"):
            r["issue"] = str(e["biblio_issue"])
        if not r["pages"] and e.get("biblio_pages"):
            r["pages"] = e["biblio_pages"]
        r["enriched"] = bool(e)

    def sort_key(r):
        return (-(int(r["year"]) if r["year"] else 0), r["title"].lower())
    records.sort(key=sort_key)

    payload = {
        "schema_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": {
            "zotero_group": ZOTERO_GROUP_ID,
            "zotero_collection": ZOTERO_COLLECTION_ID,
            "zotero_library_version": library_version,
        },
        "count": len(records),
        "doi_backfilled": backfilled,
        "publications": records,
    }
    return payload


if __name__ == "__main__":
    out_path = sys.argv[1] if len(sys.argv) > 1 else "publications.json"
    payload = build()
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    enriched = sum(1 for p in payload["publications"] if p.get("enriched"))
    print(f"Wrote {out_path}: {payload['count']} publications, "
          f"{enriched} enriched, {payload['doi_backfilled']} DOIs backfilled by title "
          f"(library version {payload['source']['zotero_library_version']})")
