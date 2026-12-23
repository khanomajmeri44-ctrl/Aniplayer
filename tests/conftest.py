"""Keep provider injection confined to tests of the real independent factory."""
import pytest
from runtime_test_support import capture_runtime_assembly


@pytest.fixture(autouse=True)
def runtime_assembly_observation():
    with capture_runtime_assembly():
        yield
