from importlib.metadata import version

import carla_new_python


def test_package_import_and_metadata():
    assert carla_new_python.__name__ == "carla_new_python"
    assert version("carla-new-python")  == "0.0.1"
