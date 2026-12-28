# BaurechtRAG

**Search German building regulations by place and date, compare versions and follow citations to the original text.**

I built BaurechtRAG so AI assistants can answer questions like “What did this rule say when I filed my building application?” It covers selected federal, Bavarian and Passau regulations.

## Example search

> Was ist der Unterschied zwischen reinen und allgemeinen Wohngebieten?
>
> How do purely residential and general residential zones differ?

For Passau on 1 January 2025, the first two results were the relevant definitions from Germany’s Building Use Ordinance.

| Source | Retrieved text |
|---|---|
| [BauNVO § 3(1)](https://www.gesetze-im-internet.de/baunvo/__3.html) | Reine Wohngebiete dienen dem Wohnen. |
| [BauNVO § 4(1)](https://www.gesetze-im-internet.de/baunvo/__4.html) | Allgemeine Wohngebiete dienen **vorwiegend** dem Wohnen. |

The key word is **vorwiegend** (“primarily”). Readers can open each source to compare permitted uses and exceptions.

## What I built

- A search engine that combines keyword and semantic search with a knowledge graph linking related provisions.
- Seven read-only tools that let AI assistants search, compare versions and check citation dates through the Model Context Protocol (MCP).
- An optional AI agent that checks quotations against source passages and can decline to answer when evidence is insufficient.

**Built with** Python, PostgreSQL, pgvector, BGE-M3, LangGraph and Docker.

## Setup

You’ll need Python 3.12+, PostgreSQL with pgvector and separately imported legal texts. See the [setup and operations guide](docs/operations.md).

## Scope and license

[Historical coverage](docs/corpus-review.md) is incomplete. Verify dates and wording with official sources. This independent project provides no legal advice and has no affiliation with kibaudi.

[MIT License](LICENSE) · [Legal sources and reuse terms](docs/sources.md)
