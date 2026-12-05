# AGENTS.md

Guidance for AI agents and developers working in this repository.

## What this repo does

This repo maintains `publications.json`, the data behind the Edinburgh Cancer
Informatics publications page at https://cancer-data.ecrc.ed.ac.uk/. A GitHub
Actions workflow runs daily, reads a vetted Zotero collection, enriches it from
OpenAlex, discovers new candidate publications, writes enriched candidates to
Zotero Review, and commits the generated outputs. WordPress reads the committed
file over the jsDelivr CDN. There is no server and no database.

The source of truth is a Zotero group collection that a human curates. OpenAlex
provides discovery and enrichment only. Nothing reaches the page without passing
through the Zotero vetting step.

## Layout

- `scripts/build_publications.py`: reads the approved Zotero collection,
  enriches each DOI from OpenAlex (citation count, open access, volume, issue,
  pages), backfills missing DOIs by confident title match, and writes
  `publications.json`. Standard library only, no dependencies.
- `scripts/discover_candidates.py`: queries OpenAlex by ORCID for each author in
  `authors.json`, then by any configured OpenAlex author entity IDs, removes
  anything already filed in Zotero (by DOI, then by normalised title), enriches each
  candidate DOI from Crossref first and OpenAlex `biblio` as fallback, and adds
  the rest to the Review collection for a human to triage. It writes richer
  Zotero Review items including publication title, volume, issue, pages, date,
  DOI, URL and authors where available. A work whose title matches a filed item
  under a different DOI (usually a preprint now published) is held back and
  listed as a version update. Also writes `candidates.json` and
  `candidates_for_review.md` as logs, with a per-author table of works returned
  per identifier and a warning for anyone whose identifiers returned nothing.
  Requires `pyzotero`.
- `scripts/audit_pubmed.py`: an independent check on discovery. Searches PubMed
  per author for `(<term>) AND (Edinburgh[Affiliation]) AND (<since_year>:<this
  year>[PDAT])`, keeps only hits where Edinburgh is on that author's own
  `Author` element, and classifies each against all three collections as
  `present`, `version_update` or `missing`. Writes `audit_findings.json` and
  `audit_for_review.md`. Files `missing` items into Review, tagged
  `source-pubmed-audit`, only when `AUDIT_WRITE_ZOTERO=1`, capped by
  `AUDIT_MAX_ADD` (default 25). Never writes version updates. Requires
  `pyzotero`. Its small helpers are deliberately duplicated, not shared, so
  the build stays dependency-free.
- `authors.json`: the team. One entry per person with an `orcid`, plus optional
  fields: `since_year` narrows that person's scan window (the default is 2015);
  `openalex_id` (string) or `openalex_ids` (list) add OpenAlex author entity IDs
  to query alongside the ORCID; `pubmed_term` overrides the audit's derived
  author term (surname plus first initials), for example `"Hall PS[Author]"`;
  `_note` is free text for why an override exists.
- `.github/workflows/build.yml`: runs both scripts daily and on demand, updates
  the standing GitHub Review issue when new candidates are found, then commits
  the outputs.
- `.github/workflows/audit.yml`: runs the PubMed audit monthly on the 1st and on
  demand. Dispatch inputs `write_zotero` (boolean, default false) and `max_add`.
  Scheduled runs never write to Zotero. Commits the two reports and writes the
  top of the markdown to the run summary.
- `publications.json`, `candidates.json`, `candidates_for_review.md`,
  `audit_findings.json`, `audit_for_review.md`: generated and committed outputs.
  Do not edit by hand.
- The WordPress plugin is not in this repo. It lives on the WordPress server and
  only reads `publications.json`.

## Zotero collections (group 4536042)

- Web-Publications `X3G67CXM`: approved. This is what the page shows.
- Review `69RXNW6D`: the auto-filled inbox. Triage happens here.
- Rejected `5DCC26JV`: suppressed items.

Triage convention: approve by moving an item from Review into Web-Publications,
reject by moving it into Rejected. Discovery dedups across all three collections,
so a sorted item never returns.

## Configuration

All configuration is via GitHub Actions secrets, never in code:

- `ZOTERO_API_KEY`: needs read and write on the group. Reads alone work without
  it because the group is public, but the discovery write needs it.
- `ZOTERO_COLLECTION_ID` = `X3G67CXM`
- `ZOTERO_REVIEW_COLLECTION_ID` = `69RXNW6D`
- `ZOTERO_REJECTED_COLLECTION_ID` = `5DCC26JV`
- `OPENALEX_MAILTO`: an email address, for the OpenAlex polite pool. The audit
  also sends it to NCBI E-utilities as the contact address.
- `OPENALEX_API_KEY`: a free OpenAlex key from
  https://openalex.org/settings/api. Build and discovery send it as `api_key`
  on OpenAlex requests. Without it, OpenAlex charges keyless requests to a
  $0.10/day budget shared by everyone on the same IP address. GitHub runners
  share IPs, so that budget is often spent before our run and the build fails
  with a 429.
- `NCBI_API_KEY` (optional): raises the E-utilities rate limit from 3 to 10
  requests per second for the audit. Create one under Account settings at
  https://account.ncbi.nlm.nih.gov/.

The group ID `4536042` is public and is set directly in the workflow and scripts.
The workflow also uses the built-in GitHub Actions `GITHUB_TOKEN` with
`issues: write` permission to maintain a standing GitHub issue named
`Zotero review queue` when new Review candidates are found. The issue body is
updated with `candidates_for_review.md`, and a comment mentions `@peterhall001`
so GitHub sends an account notification. The issue includes the online Zotero
Review collection URL:
https://www.zotero.org/groups/4536042/items/collectionKey/69RXNW6D. No SMTP or
email secrets are required.

## Running locally

Build (read-only, no key needed):

```
OPENALEX_MAILTO=you@example.org ZOTERO_COLLECTION_ID=X3G67CXM \
  python scripts/build_publications.py publications.json
```

Discover (writes to Zotero only when the review collection and a write-scoped key
are both set; otherwise it logs and writes nothing):

```
pip install pyzotero
OPENALEX_MAILTO=you@example.org ZOTERO_COLLECTION_ID=X3G67CXM \
  ZOTERO_REVIEW_COLLECTION_ID=69RXNW6D ZOTERO_REJECTED_COLLECTION_ID=5DCC26JV \
  ZOTERO_API_KEY=... SINCE_YEAR=2024 \
  python scripts/discover_candidates.py
```

Use a recent `SINCE_YEAR` when testing so you do not pull the whole
back-catalogue into Review. To test discovery without writing, leave
`ZOTERO_API_KEY` unset but keep `ZOTERO_REVIEW_COLLECTION_ID` set, so that
items already in Review are still deduplicated.

Audit (dry run unless `AUDIT_WRITE_ZOTERO=1`):

```
OPENALEX_MAILTO=you@example.org ZOTERO_COLLECTION_ID=X3G67CXM \
  ZOTERO_REVIEW_COLLECTION_ID=69RXNW6D ZOTERO_REJECTED_COLLECTION_ID=5DCC26JV \
  python scripts/audit_pubmed.py
```

Read `audit_for_review.md` before ever turning writing on.

## Fresh Review rebuilds

If nothing has been vetted yet, it is acceptable to manually empty or recreate
the Zotero Review collection and let discovery repopulate it. This is often the
cleanest way to get better bibliographic metadata into Zotero because discovery
now creates Review items from DOI metadata with this precedence:

1. Crossref publisher metadata.
2. OpenAlex `biblio` fields as fallback.
3. Blank Zotero fields only when neither source has a value.

Even during a fresh rebuild, do not auto-populate Web-Publications directly from
OpenAlex discovery. Review remains the safety gate because OpenAlex author
matching can include false positives.

## publications.json schema (version 2)

Top level: `schema_version`, `generated_at`, `source`, `count`,
`doi_backfilled`, `publications`.

Each publication: `zotero_key`, `item_type`, `title`, `authors` (a list of
`{family, given}`), `year`, `venue`, `volume`, `issue`, `pages`, `doi`, `url`,
`cited_by_count`, `is_oa`, `oa_url`, `enriched`, `doi_source` (one of `zotero`,
`openalex-title-match`, or null), and `title_match_score`.

## Conventions and things that will bite you

- Dedup must match on title as well as DOI. Some Zotero items have no DOI, and a
  DOI-only check re-adds them from OpenAlex as duplicates. This has already
  happened once and produced a large number of duplicate records. Discovery and
  the audit both match on normalised title (exact, then difflib at 0.92).
- An ORCID in `authors.json` guarantees nothing. OpenAlex's `author.orcid`
  filter matches the ORCID on its own author entity, not the ORCID in the
  Crossref deposit or the person's ORCID record. If OpenAlex attaches a paper to
  an entity with a null `orcid`, discovery never sees it and no error is raised.
  A blind run and a quiet month look identical. To diagnose a missing paper,
  fetch the work from OpenAlex and check the `orcid` of each author entity in
  its `authorships`. The fix for a correct but unlinked entity is an
  `openalex_id`. Do not add orphan split entities (for example a stray "P Hall")
  without checking them; they are volatile and can be conflated with namesakes.
  The PubMed audit is the safety net for splits.
- After any change to discovery or `authors.json`, read the per-author table at
  the foot of `candidates_for_review.md`. A row of zeros means discovery is
  blind for that person.
- A 429 from OpenAlex can mean a spent daily budget, not a rate limit. OpenAlex
  meters access and says so in the 429 body. Build and discovery both raise
  `OpenAlexBudgetExhausted` and fail the run rather than backing off and
  reporting nothing. If it happens, first check that the `OPENALEX_API_KEY`
  secret is set; a keyless run shares its budget with other runner users.
  Never log a full OpenAlex URL: it carries the key. Log the host only.
- The PubMed audit uses broad author terms on purpose. Single initials pull in
  namesakes (a different L Ng, for example), but narrowing Peter Hall to
  `Hall PS` would lose more of his own papers than it saves. Triage the report
  by hand and give obvious offenders an explicit `pubmed_term`.
- OpenAlex author clustering is unreliable. It mixes our Peter Hall with an
  unrelated urban planner of the same name. This is why discovery feeds a human
  review step rather than the page directly. Never wire OpenAlex straight to the
  published list.
- Enrichment keys on DOI. Items with no DOI in Zotero get no citation count or
  open-access link unless the title-match backfill resolves one. Adding the DOIs
  in Zotero is the durable fix and also closes the dedup blind spot above.
- For volume, issue and pages in newly discovered Review items, prefer Crossref
  by DOI because it usually reflects publisher bibliographic metadata. Keep
  OpenAlex `biblio` as fallback. Build-time OpenAlex enrichment fills missing
  fields in `publications.json` only; discovery is what writes these fields into
  Zotero for new Review items.
- The build is dependency-free on purpose. Keep it that way. Only discovery uses
  `pyzotero`.
- `generated_at` changes on every run, so every build commits. This is
  deliberate. It keeps the scheduled workflow from being disabled after 60 days
  of no repository activity.
- Be polite to OpenAlex: send `mailto`, batch DOIs in groups of 50 or fewer, and
  keep the retry and backoff on 429 and 5xx responses.
- Do not add an `itemType` filter to the Zotero read URL. The API rejects
  multi-type negation and this broke the build once. Filter item types in code
  instead.
- Citations on the page follow Vancouver style, capped at 20 authors then et al.
- The workflow can fail in the final "Commit logs if changed" step even after
  Zotero has populated successfully. One known cause is a push race: the action
  starts on an older commit, discovery writes to Zotero, then `origin/main` moves
  before the action tries to push generated JSON/markdown. In that case, the
  Zotero write is already done; rerun the workflow or rebase/pull before pushing.

## What an agent should not do here

- Do not commit secrets or hard-code API keys. If a key appears in a diff or a
  log, treat it as compromised and have it rotated.
- Do not auto-approve candidates into Web-Publications. The human vetting gate is
  the whole point of the design.
- Do not perform destructive Zotero operations such as deletes or merges from a
  script. Duplicate cleanup is done by hand in the Zotero client.
- Do not edit the generated JSON or markdown outputs directly. Change the scripts
  and let the workflow regenerate them.
