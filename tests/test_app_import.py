"""Import and database startup smoke tests for the deployed FastAPI app."""
import importlib


def test_fastapi_application_imports():
    module = importlib.import_module("app")
    assert module.app.title
    assert callable(module.app)


def test_database_initialization_runs():
    module = importlib.import_module("app")
    module.initialize_database()
