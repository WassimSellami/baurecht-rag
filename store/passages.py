"""Structure-aware passage creation for legal provision versions."""

from __future__ import annotations

import re
from typing import TypedDict

_PARAGRAPH_MARKER = re.compile(
    r"(?<!\w)\((?P<number>\d+[a-z]?)\)\s*",
    re.IGNORECASE,
)
_ITEM_MARKER = re.compile(r"(?<!\w)(?P<number>\d{1,2})\.\s+(?=[A-ZÄÖÜ(])")
_COMPACT_ITEM_MARKER = re.compile(r"(?<!\w)(?P<number>\d{1,2})\.\s*(?=[^\W\d_])")
_MONTH = re.compile(r"(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\b", re.IGNORECASE)


class Passage(TypedDict):
    chunk_id: str
    ordinal: int
    citation: str
    chunk_type: str
    chunk_label: str | None
    text: str


def build_passages(
    version_id: str, law_id: str, article_number: str, text: str
) -> list[Passage]:
    """Split a provision into paragraphs and numbered items when identifiable."""
    if article_number.startswith("Anlage "):
        rows = []
        for ordinal, line in enumerate(text.splitlines()):
            match = re.match(r"Nr\. \d+(?:\.\d+)*\b", line)
            if not match:
                raise ValueError(f"Malformed annex row in {version_id}")
            label = match.group()
            rows.append(Passage(
                chunk_id=f"{version_id}#passage-{ordinal:04d}", ordinal=ordinal,
                citation=f"{article_number} {label}", chunk_type="item",
                chunk_label=label, text=f"{article_number} {line}",
            ))
        return rows
    kind = "Art." if law_id == "by/baybo" else "§"
    base_citation = f"{kind} {article_number}"
    paragraph_matches = list(_PARAGRAPH_MARKER.finditer(text))
    segments: list[tuple[str | None, str]] = []

    if not paragraph_matches:
        segments.append((None, text.strip()))
    else:
        for index, match in enumerate(paragraph_matches):
            start = 0 if index == 0 else match.start()
            end = (
                paragraph_matches[index + 1].start()
                if index + 1 < len(paragraph_matches)
                else len(text)
            )
            segments.append((match.group("number"), text[start:end].strip()))

    passages: list[Passage] = []
    for paragraph_number, segment in segments:
        paragraph_label = (
            f"Abs. {paragraph_number.casefold()}" if paragraph_number else None
        )
        item_matches = [m for m in _ITEM_MARKER.finditer(segment) if not _MONTH.match(segment[m.end():])]
        if item_matches:
            numbers = [int(match.group("number")) for match in item_matches]
            numbered_sequence = (
                len(numbers) > 1
                and numbers == list(range(numbers[0], numbers[0] + len(numbers)))
            )
            has_list_intro = segment[: item_matches[0].start()].rstrip().endswith(
                (":", ";")
            )
            if not numbered_sequence and not has_list_intro:
                item_matches = []
        if not item_matches:
            # Some official PDFs concatenate list markers and their text ("1.folgende").
            # Restrict the fallback to an explicit list introduction and a sequence.
            compact = list(_COMPACT_ITEM_MARKER.finditer(segment))
            first = next((i for i, m in enumerate(compact)
                          if m.group("number") == "1"
                          and re.search(r"\bsind\s*$", segment[:m.start()], re.IGNORECASE)
                          and re.match(r"folgende\b", segment[m.end():], re.IGNORECASE)), None)
            if first is not None:
                numbered = []
                for match in compact[first:]:
                    if _MONTH.match(segment[match.end():]):
                        continue
                    if int(match.group("number")) == len(numbered) + 1:
                        numbered.append(match)
                if len(numbered) > 1:
                    item_matches = numbered
        if not item_matches:
            parts = [(None, segment)]
        else:
            parts = []
            prefix_end = item_matches[0].start()
            intro = segment[:prefix_end].strip()
            if prefix_end:
                parts.append((None, intro))
            for index, match in enumerate(item_matches):
                end = (
                    item_matches[index + 1].start()
                    if index + 1 < len(item_matches)
                    else len(segment)
                )
                parts.append((match.group("number"), f"{intro} {segment[match.start() : end].strip()}".strip()))

        for item_number, passage_text in parts:
            if not passage_text:
                continue
            labels = [label for label in (paragraph_label, f"Nr. {item_number}" if item_number else None) if label]
            chunk_type = "item" if item_number else "paragraph" if paragraph_number else "provision"
            chunk_label = " ".join(labels) or None
            citation = f"{base_citation} {chunk_label}" if chunk_label else base_citation
            ordinal = len(passages)
            passages.append(
                {
                    "chunk_id": f"{version_id}#passage-{ordinal:04d}",
                    "ordinal": ordinal,
                    "citation": citation,
                    "chunk_type": chunk_type,
                    "chunk_label": chunk_label,
                    "text": passage_text,
                }
            )

    return passages
