"""Build a patient summary from that patient's own DeepPhe output.

The summary carries DeepPhe's cancers and concepts as DeepPhe emitted them. Nothing is
renamed, regrouped, merged or deleted here; any grouping is a display-time choice.
"""

from __future__ import annotations

from typing import Any

# Links into the _Doc.json files. They are by far the largest field and the patient
# endpoints already serve them, so summaries leave them out.
_OMITTED_CONCEPT_KEYS = frozenset({"mentionIds"})


def build_patient_summary(
    patient_id: str,
    sequential_id: int,
    demographics: dict[str, str | None],
    concepts_json: Any | None,
    cancers_json: Any | None,
) -> dict[str, Any]:
    """Return the summary for one patient. A file the patient doesn't have gives []."""
    if concepts_json is not None and not isinstance(concepts_json, dict):
        raise ValueError("a _Concepts.json file is not a JSON object")
    if cancers_json is not None and not isinstance(cancers_json, list):
        raise ValueError("a _Cancers.json file is not a JSON array")
    concepts = (concepts_json or {}).get("concepts") or []
    return {
        "patient_id": patient_id,
        "sequential_id": sequential_id,
        "demographics": demographics,
        "cancers": cancers_json or [],
        "concepts": [
            {k: v for k, v in concept.items() if k not in _OMITTED_CONCEPT_KEYS}
            for concept in concepts
        ],
    }
