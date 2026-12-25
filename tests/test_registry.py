from pathlib import Path

from trading_os.contracts import validate_strategy
from trading_os.registry import (
    load_registry,
    load_strategy,
    load_version,
    resolve_version_path,
    validate_registry,
)


def test_registry_resolves_public_colon_version_id():
    root = Path(__file__).resolve().parents[1]
    registry = load_registry(root)
    assert validate_registry(registry, root) == []
    assert load_strategy(root, "stg-example-c")["rule_versions"] == ["stg-example-c:v1"]
    assert resolve_version_path(root, "stg-example-c:v1").name == "stg-example-c-v1.yaml"
    version = load_version(root, "stg-example-c:v1")
    assert version["rules"][0]["operands"]["field"] == "strategy.setup_tags"


def test_retired_strategies_load_and_validate():
    root = Path(__file__).resolve().parents[1]
    registry = load_registry(root)
    assert validate_registry(registry, root) == []
    retired = {s["strategy_id"]: s for s in registry["strategies"] if s.get("status") == "retired"}
    assert {"stg-example-b", "stg-example-g", "stg-example-l"} <= set(retired)
    liq = load_strategy(root, "stg-example-g")
    assert liq["status"] == "retired"
    assert "example_g" in liq["legacy_aliases"]
    assert liq["parent_strategy_id"] == "stg-example-e"
    assert load_strategy(root, "stg-example-f")["status"] == "active"
    assert load_strategy(root, "stg-example-e")["status"] == "active"


def test_parent_strategy_id_must_resolve():
    root = Path(__file__).resolve().parents[1]
    registry = load_registry(root)
    registry["strategies"].append({
        "strategy_id": "stg-orphan",
        "classification": "variant",
        "status": "retired",
        "parent_strategy_id": "stg-does-not-exist",
        "rule_versions": [],
    })
    errors = validate_registry(registry, root)
    assert any(e["path"].endswith("parent_strategy_id") for e in errors)


def test_strategy_status_is_vocab_controlled():
    base = {"strategy_id": "stg-x", "classification": "independent_system", "rule_versions": []}
    assert validate_strategy({**base, "status": "retired"}) == []
    assert validate_strategy({**base, "status": "active"}) == []
    bad = validate_strategy({**base, "status": "mothballed"})
    assert any(e.path == "status" for e in bad)


def test_legacy_aliases_must_be_string_list():
    base = {
        "strategy_id": "stg-x",
        "classification": "independent_system",
        "status": "retired",
        "rule_versions": [],
    }
    assert validate_strategy({**base, "legacy_aliases": ["a", "b"]}) == []
    bad = validate_strategy({**base, "legacy_aliases": ["a", 3]})
    assert any(e.path == "legacy_aliases" for e in bad)
