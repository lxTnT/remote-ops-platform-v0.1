"""Finite reviewed database upgrades for the controlled release runner."""

from .core import ReleaseError

BACKEND_0024 = "20261003_0024"
BACKEND_0025 = "20261016_0025"
BACKEND_0026 = "20261019_0026"
BACKEND_0027 = "20261029_0027"
BACKEND_0028 = "20261121_0028"
BACKEND_0029 = "20261124_0029"
BACKEND_0030 = "20261125_0030"
BACKEND_0031 = "20261126_0031"
BACKEND_0032 = "20261126_0032"
BACKEND_0033 = "20261127_0033"
BACKEND_0034 = "20261127_0034"
BACKEND_0035 = "20261127_0035"
BACKEND_0036 = "20261127_0036"
BACKEND_0037 = "20261204_0037"
BACKEND_0038 = "20261208_0038"
BACKEND_0039 = "20261222_0039"
BACKEND_0040 = "20261224_0040"
BACKEND_0041 = "20261226_0041"
GATEWAY_0003 = "0003_fe01221_event_contract"
GATEWAY_0004 = "0004_fe010_collaboration"
FE010_SOURCE_COMMIT = "44b4bcb5bad470eba134d5ca0b964ca6c5c95711"
ASSET_LIST_SOURCE_COMMIT = "2c381597faf6843e4fd8790d26031c104409c65e"
HOSPITAL_ACCESS_SOURCE_COMMIT = "f3bbfd64d38f57825da2c8666d4cbdccd96387bb"
DOMAIN_SELF_SERVICE_SOURCE_COMMIT = "1fd7a4497db9f814e4b22d5a57ffb735c43f2654"
SOURCE_0026_COMMIT = "06b35a505c28a49b1d997049203a87f15d7fcce7"
SOURCE_0025_COMMIT = "717538c9295cf525e7b9d0d679accbbc199860a7"
SOURCE_0026_COMMITS = frozenset(
    {
        SOURCE_0026_COMMIT,
        "71e0e323cb85055dedefcb5acc10b357c79dd866",  # v0.14.1 administrator configuration
    }
)
APP_UPGRADE_PAIRS = frozenset({
    (BACKEND_0028, BACKEND_0029),
    (BACKEND_0029, BACKEND_0030),
    (BACKEND_0030, BACKEND_0031),
    (BACKEND_0031, BACKEND_0032),
    (BACKEND_0032, BACKEND_0033),
    (BACKEND_0032, BACKEND_0034),
    (BACKEND_0033, BACKEND_0034),
    (BACKEND_0034, BACKEND_0035),
    (BACKEND_0034, BACKEND_0036),
    (BACKEND_0035, BACKEND_0036),
    (BACKEND_0036, BACKEND_0037),
    (BACKEND_0037, BACKEND_0038),
    (BACKEND_0038, BACKEND_0039),
    (BACKEND_0039, BACKEND_0040),
    (BACKEND_0040, BACKEND_0041),
})
RETAINED_SCHEMA_PAIRS = frozenset(
    (head, head) for head in (BACKEND_0028, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041)
)
APPROVED_SCHEMA_PAIRS = frozenset(
    {
        (BACKEND_0024, BACKEND_0025),
        (BACKEND_0025, BACKEND_0026),
        (BACKEND_0026, BACKEND_0027),
        (BACKEND_0027, BACKEND_0028),
        *APP_UPGRADE_PAIRS,
    }
)


def schema_pair(source_head, target_head):
    pair = (source_head, target_head)
    if pair not in APPROVED_SCHEMA_PAIRS:
        raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
    return pair


def spec_schema_pair(spec):
    try:
        heads = (spec["source"]["head"], spec["target"]["head"])
        mode = spec.get("mode")
        retained = mode == "retained_rollback"
        app_upgrade = mode == "app_upgrade"
        if mode not in {None, "dual_upgrade", "retained_rollback", "app_upgrade"}:
            raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
        if retained and heads not in RETAINED_SCHEMA_PAIRS:
            raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
        if app_upgrade != (heads in APP_UPGRADE_PAIRS):
            raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
        backend = heads if retained else schema_pair(*heads)
        if backend[1] in {BACKEND_0028, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
            gateway = spec["gateway"]
            if (
                spec["version"] != 2
                or gateway["source"]["head"] != (GATEWAY_0004 if retained or app_upgrade else GATEWAY_0003)
                or gateway["target"]["head"] != GATEWAY_0004
            ):
                raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
        elif spec.get("version", 1) != 1 or "gateway" in spec or mode is not None:
            raise ReleaseError("SCHEMA_TRANSITION_UNSUPPORTED")
        return backend
    except (KeyError, TypeError):
        raise ReleaseError("SCHEMA_TRANSITION_INVALID") from None


def require_schema_source_commit(source_head, target_head, source_commit):
    """Check the precise source releases qualified for each reviewed upgrade."""
    allowed = {
        (BACKEND_0040, BACKEND_0041): {"4120f870099d414906fedcf2499f287aaa75c9cb"},
        (BACKEND_0039, BACKEND_0040): {"fe8f36269811aa35f18091d90f3c62c0f1236e21"},
        (BACKEND_0038, BACKEND_0039): {"e7bb874e1688962d20360afa53db33745d4e58fb"},
        (BACKEND_0037, BACKEND_0038): {"d6e72ee70593dda1cfb3ac93b0517b4d277a70d4"},
        (BACKEND_0036, BACKEND_0037): {"359472e5e2a6c890d0f822192e14206b5b6f9a39"},
        (BACKEND_0025, BACKEND_0026): {SOURCE_0025_COMMIT},
        (BACKEND_0026, BACKEND_0027): SOURCE_0026_COMMITS,
        (BACKEND_0027, BACKEND_0028): {FE010_SOURCE_COMMIT},
        (BACKEND_0028, BACKEND_0029): {ASSET_LIST_SOURCE_COMMIT},
        (BACKEND_0029, BACKEND_0030): {HOSPITAL_ACCESS_SOURCE_COMMIT},
        (BACKEND_0030, BACKEND_0031): {DOMAIN_SELF_SERVICE_SOURCE_COMMIT},
        (BACKEND_0031, BACKEND_0032): {"df563a28d482263e946bd5fafb786098c7cb2867"},
        (BACKEND_0032, BACKEND_0034): {"c1d09acefb32bb80cb365ec75f92d29a613b57db"},
        (BACKEND_0034, BACKEND_0036): {"36e45aafb1f3f8cefd1203710529ea19fe6bb449"},
        (BACKEND_0035, BACKEND_0036): {"a93cc477fb299a27c05e2ffe05d720303659a072"},
        (BACKEND_0034, BACKEND_0035): {"36e45aafb1f3f8cefd1203710529ea19fe6bb449"},
        (BACKEND_0033, BACKEND_0034): {
            "236dbc686aaf3c525dadd7232326376167834fc4", "f3802464c0ab6435cd0bb2ba07ab083220922fc4",
        },
        (BACKEND_0032, BACKEND_0033): {"c6fd19585fc74d9a5c97f0b4374ff95a68885c43"},
    }.get((source_head, target_head))
    if allowed is not None and source_commit not in allowed:
        raise ReleaseError("SCHEMA_SOURCE_IMAGE_MISMATCH")
