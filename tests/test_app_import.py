"""Import smoke test: catches missing runtime packages and app import errors."""
import importlib


def test_fastapi_application_imports():
    module = importlib.import_module("app")
    assert module.app.title
    assert callable(module.app)
