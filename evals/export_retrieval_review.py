"""Export a fixed retrieval review set from the local search API."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_URL = "http://127.0.0.1:8765/api/search"
PLACE_ID = "de-by-passau"
OUTPUT_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "retrieval_review.json"
)

QUESTIONS = (
    (
        "Q01",
        "2026-12-21",
        "Was war der Unterschied zwischen einem reinen und einem allgemeinen Wohngebiet?",
    ),
    ("Q02", "2026-12-21", "§ 4 BauNVO"),
    ("Q03", "2026-12-21", "BauNVO § 4 Abs. 2 Nr. 2"),
    (
        "Q04",
        "2026-12-21",
        "Darf ein kleiner Lebensmittelladen in einem reinen Wohngebiet eröffnet werden, wenn er den täglichen Bedarf der Anwohner deckt?",
    ),
    (
        "Q05",
        "2026-12-21",
        "Sind Tankstellen in einem allgemeinen Wohngebiet generell zulässig oder nur ausnahmsweise?",
    ),
    (
        "Q06",
        "2026-12-21",
        "Sind in einem allgemeinen Wohngebiet auch Garagen für einen Bedarf zulässig, der nicht durch die zugelassene Nutzung entsteht?",
    ),
    (
        "Q07",
        "2026-12-21",
        "Kann ein Bebauungsplan einen Laden ausschließen, obwohl diese Nutzungsart im allgemeinen Wohngebiet nach der BauNVO grundsätzlich zulässig ist?",
    ),
    ("Q08", "2025-12-31", "Art. 82c BayBO"),
    ("Q09", "2026-01-01", "Art. 82c BayBO"),
    (
        "Q10",
        "2026-01-01",
        "Gilt die bayerische Bau-Turbo-Regelung des Art. 82c auch für einen Bauantrag, der schon im Dezember 2025 eingereicht wurde?",
    ),
)


def _read_error_response(body: bytes) -> object:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return body.decode("utf-8", errors="replace")


def _request_error(
    error_type: str, message: str, **details: object
) -> dict[str, object]:
    return {"type": error_type, "message": message, **details}


def _search(
    question: str, effective_date: str
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    payload = json.dumps(
        {
            "query": question,
            "as_of": effective_date,
            "place": PLACE_ID,
            "limit": 5,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        API_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=60) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read()
        return None, _request_error(
            "http_error",
            f"Search API returned HTTP {exc.code}",
            http_status=exc.code,
            response=_read_error_response(body),
        )
    except URLError as exc:
        return None, _request_error(
            "connection_error",
            str(exc.reason),
        )
    except (TimeoutError, OSError) as exc:
        return None, _request_error("connection_error", str(exc))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, _request_error("invalid_response", str(exc))

    if not isinstance(data, dict):
        return None, _request_error(
            "invalid_response",
            "Search API response must be a JSON object",
        )
    if not isinstance(data.get("results"), list):
        return None, _request_error(
            "invalid_response",
            "Search API response did not contain a results list",
            response=data,
        )
    return data, None


def main() -> None:
    exported_questions: list[dict[str, object]] = []
    for question_id, effective_date, question in QUESTIONS:
        response, error = _search(question, effective_date)
        if error is not None:
            exported_questions.append(
                {
                    "id": question_id,
                    "question": question,
                    "place_id": PLACE_ID,
                    "effective_date": effective_date,
                    "retrieved_passages": [],
                    "retrieval_status": None,
                    "error": error,
                }
            )
            continue

        assert response is not None
        notice = response.get("notice")
        warnings = [notice] if isinstance(notice, str) and notice else []
        exported_questions.append(
            {
                "id": question_id,
                "question": question,
                "place_id": PLACE_ID,
                "effective_date": effective_date,
                "retrieved_passages": response["results"],
                "retrieval_status": {
                    "effective_date": response.get("effective_as_of"),
                    "place_scope": response.get("place"),
                    "retrieval_mode": response.get("mode"),
                    "warnings": warnings,
                },
                "error": None,
            }
        )

    OUTPUT_PATH.write_text(
        json.dumps(exported_questions, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(exported_questions)} questions to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
