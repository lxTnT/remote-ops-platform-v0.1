"""Finite reviewed Backend upgrade pairs; legacy constants remain meaningful."""

from .core import ReleaseError

BACKEND_0024 = "20261003_0024"
BACKEND_0025 = "20261016_0025"
BACKEND_0026 = "20261019_0026"
BACKEND_0027 = "20261029_0027"
SOURCE_0026_COMMIT = "06b35a505c28a49b1d997049203a87f15d7fcce7"
SOURCE_0025_COMMIT = "717538c9295cf525e7b9d0d679accbbc199860a7"
SOURCE_0026_COMMITS = frozenset(
    {
        SOURCE_0026_COMMIT,
        "71e0e323cb85055dedefcb5acc10b357c79dd866",  # v0.14.1 administrator configuration
    }
)
APPROVED_SCHEMA_PAIRS = frozenset(
    {(BACKEND_0024, BACKEND_0025), (BACKEND_0025, BACKEND_0026), (BACKEND_0026, BACKEND_0027)}
)


def schema_pair(source_head, target_head):
    pair = (source_head, target_head)
    if pair not in APPROVED_SCHEMA_PAIRS:
        raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
    return pair


def spec_schema_pair(spec):
    try:
        return schema_pair(spec["source"]["head"], spec["target"]["head"])
    except (KeyError, TypeError):
        raise ReleaseError("SCHEMA_TRANSITION_INVALID") from None


def require_schema_source_commit(source_head, target_head, source_commit):
    """Check the precise source releases qualified for each reviewed upgrade."""
    allowed = {
        (BACKEND_0025, BACKEND_0026): {SOURCE_0025_COMMIT},
        (BACKEND_0026, BACKEND_0027): SOURCE_0026_COMMITS,
    }.get((source_head, target_head))
    if allowed is not None and source_commit not in allowed:
        raise ReleaseError("SCHEMA_SOURCE_IMAGE_MISMATCH")
