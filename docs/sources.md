# Sources and licence notes

Each source BaurechtRAG draws on, with the licence note as I read it. These notes are my reading of the sites' terms and of § 5 UrhG (German copyright act), not legal advice. No law texts are committed to this repository.

| Source | Used for | Licence note |
|---|---|---|
| [BAYERN.RECHT](https://www.gesetze-bayern.de/) | Current consolidated Bavarian law (BayBO) | Its [usage notices](https://www.gesetze-bayern.de/Content/Document/Nutzungshinweise) permit reuse of published provisions and decisions, including public redistribution, subject to general law and third-party rights; database protection remains reserved. Consolidated versions are not the authoritative gazette. |
| [Verkündungsplattform Bayern](https://www.verkuendung-bayern.de/) | Authoritative version history: the Bavarian Law Gazette with each amending law since 1945 | Laws and other official texts are not copyright-protected under § 5 UrhG. |
| [StMB — BayBO amendments](https://www.stmb.bayern.de/buw/baurechtundtechnik/bauordnungsrecht/bauordnungundvollzug/) | Effective dates of BayBO versions, some version PDFs stating "valid from X to Y" | Seed data and ground truth for version dates. Used as reference, not republished. |
| [BYAK synapse for 2025](https://www.byak.de/data/Recht/Synopse_BayBO.pdf) | Before/after table of the 2025 BayBO amendments | Used to cross-check computed diffs. Not republished. |
| [Federal API — Rechtsinformationsportal](https://digitalservice.bund.de/projekte/neues-rechtsinformationsportal) | Federal law (BauNVO) via ELI/LegalDocML; case law | Open, ELI-based, designed for validity-date filters. Test phase until ~2028, data still thin. |
| [Gesetze im Internet](https://www.gesetze-im-internet.de/) | Current federal text and BauNVO XML | The publisher permits free use and reuse of German legal texts in its offered formats. The consolidated text is not the authoritative gazette version. |
| [Passau Stadtrecht](https://www.passau.de/rathaus-buergerservice/politik/stadtrecht-satzungen-verordnungen/) | Passau statutes: Stellplatzsatzung, Werbeanlagensatzung, Stadtbildsatzung | The city's compiled collection is not the official publication; own use only; the city reserves copyright. The Amtsblatt is binding. Texts never committed or republished. |
| [Passau Amtsblatt](https://www.passau.de/) | Binding municipal publication, changes to statutes | Official gazette of the City of Passau. |
| [EUR-Lex](https://eur-lex.europa.eu/) | EU law with ELI identifiers (v2; skipped in v1) | Reuse permitted with attribution (EU reuse policy). |

## Rule for this repository

Fetchers, hashes, source URLs and version metadata are committed. Law texts are not. The Passau collection is restricted to the uses described by the city; do not publicly serve its compiled texts without confirming permission or replacing them with suitable authoritative sources. BAYERN.RECHT permits reuse of provisions under its stated conditions; other site material and third-party rights require separate review.

> **Ministry data checked on 17 Dec 2026.** The BAYERN.RECHT ministry page is cached from 29 Sep 2025 but already shows 2026 content; re-check it before each release. BayBO changes quickly — always verify version dates on fetch.
