# Corpus coverage review

Read-only review of the production database on 22 December 2026 using
`python -m store.coverage`. The counts are stored versions grouped by law and
validity range; they do not establish completeness or legal accuracy.

| Law | Stored range | Provisions |
| --- | --- | ---: |
| BayBO | 2025-10-01 through 2025-12-31 | 110 |
| BayBO | 2026-01-01 through 2026-03-31 | 111 |
| BayBO | 2026-04-01 onward | 96 |
| BauNVO | 2023-07-07 onward | 40 |
| Passau Stadtbildsatzung | 2022-05-23 onward | 14 |
| Passau Stellplatzsatzung | 2025-08-27 onward | 9 |
| Passau Werbeanlagensatzung | 2013-09-25 onward | 9 |

The blueprint's BayBO snapshots for 2025-01-01 and 2025-08-01 are not in
this inventory. Publication dates are absent for all 317 BayBO and 40 BauNVO
version records. The source PDFs explicitly state the recorded validity ranges
for [October 2025](https://www.stmb.bayern.de/assets/stmi/buw/baurechtundtechnik/24_baybo_2025-10.pdf)
and [January 2026](https://www.stmb.bayern.de/assets/stmi/buw/baurechtundtechnik/24_baybo_2026-01.pdf).
This checks those two ranges, not each provision's text or independent legal validity.

Older municipal imports used the publication date (or fetch date) as the start
date and marked publication-derived dates as verified. Publication is not proof
of commencement. All three municipal commencement dates require source-by-source
review; the database is append-only, so existing records were not automatically
changed. New municipal imports are marked unverified pending that review.

The cached BAYERN.RECHT HTML identifies its version as starting on 1 May 2026; the earlier loader incorrectly assigned 1 April 2026. The loader now reads the source date and marks it unverified pending independent enactment review. The April snapshot is still missing. The official [Bayerisches Bauturbo-Gesetz](https://www.verkuendung-bayern.de/gvbl/2026-745/) changes specified BayBO articles from 1 January 2027, so the cached pre-2027 text for those articles is bounded at 31 December 2026. The new 2027 text is not yet in the corpus. Missing source coverage must not be interpreted as repeal or proof of invalidity.
