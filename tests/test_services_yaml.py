"""Tests for services.yaml and translation parity."""
import json
from pathlib import Path
import re

INTEGRATION_DIR = (
    Path(__file__).resolve().parent.parent / "custom_components" / "brunata_online"
)


def _registered_service_names() -> set[str]:
    init_source = (INTEGRATION_DIR / "__init__.py").read_text(encoding="utf-8")
    return set(re.findall(r'^SERVICE_[A-Z0-9_]+\s*=\s*"([^"]+)"', init_source, re.M))


def test_services_yaml_and_translations_exist_and_match():
    registered = _registered_service_names()
    assert registered == {"update_data"}

    services_yaml = INTEGRATION_DIR / "services.yaml"
    assert services_yaml.is_file()
    raw_yaml = services_yaml.read_text(encoding="utf-8")
    assert raw_yaml.strip()

    try:
        import yaml

        parsed_yaml = yaml.safe_load(raw_yaml)
        assert isinstance(parsed_yaml, dict)
        assert set(parsed_yaml.keys()) == registered
        for svc in registered:
            assert isinstance(parsed_yaml[svc], dict)
    except ImportError:
        # Minimal fallback when PyYAML is not installed in the test venv
        yaml_keys = set(re.findall(r"^([a-z0-9_]+):", raw_yaml, re.M))
        assert yaml_keys == registered

    for rel_path in ("strings.json", "translations/en.json"):
        path = INTEGRATION_DIR / rel_path
        assert path.is_file(), f"Missing {path}"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "services" in data
        assert set(data["services"].keys()) == registered
        for svc in registered:
            entry = data["services"][svc]
            assert entry.get("name")
            assert entry.get("description")
