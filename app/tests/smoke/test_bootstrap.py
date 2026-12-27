from pathlib import Path

import yaml

APP_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]


def test_core_dependencies_importable() -> None:
    import fastapi
    import pydantic
    import pydantic_settings
    import uvicorn

    assert fastapi.__version__
    assert pydantic.__version__
    assert pydantic_settings.__version__
    assert uvicorn.__version__


def test_example_templates_exist_and_parse_as_yaml() -> None:
    expected_templates = [
        REPO_ROOT / ".env.example",
        APP_ROOT / "examples" / "config.yaml.example",
        APP_ROOT / "examples" / "profiles" / "master_facts.yaml.example",
        APP_ROOT / "examples" / "profiles" / "tracks" / "example-track.yaml.example",
    ]
    for path in expected_templates:
        assert path.is_file(), f"Missing template: {path}"

    for yaml_path in expected_templates[1:]:
        parsed = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"Expected mapping in {yaml_path}"
        assert parsed.get("schema_version") == 1
