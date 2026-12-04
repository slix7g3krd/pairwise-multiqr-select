import pytest
import mobile.multiqr as mod

CASES = [
    ("mqr_multi_return", (1,)),
    ("mqr_position_map", (1,)),
    ("mqr_selected_jump", (1,)),
    ("mqr_result_replace", (1,)),
    ("mqr_corner_box", (1,)),
    ("mqr_session_isolate", (1,)),
    ("load_multiqr", (1,)),
    ("build_multiqr", (1,)),
    ("render_multiqr", (1,)),
    ("validate_multiqr", (1,)),
    ("metrics_multiqr", (1,)),
    ("audit_multiqr", (1,)),
    ("fallback_multiqr", (1,)),
    ("determinism_multiqr", (1,)),
    ("replay_multiqr", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
