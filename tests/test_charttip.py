import pytest
import web.charttip as mod

CASES = [
    ("cht_nearest_point", (1,)),
    ("cht_viewport_range", (1,)),
    ("cht_link_broadcast", (1,)),
    ("cht_touch_hold", (1,)),
    ("cht_empty_placeholder", (1,)),
    ("cht_unit_format", (1,)),
    ("load_charttip", (1,)),
    ("build_charttip", (1,)),
    ("render_charttip", (1,)),
    ("validate_charttip", (1,)),
    ("metrics_charttip", (1,)),
    ("audit_charttip", (1,)),
    ("fallback_charttip", (1,)),
    ("determinism_charttip", (1,)),
    ("replay_charttip", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
