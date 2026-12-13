import shutil

import pytest


def requires_tool(name):
    return pytest.mark.skipif(shutil.which(name) is None, reason=f"CRS_TOOL_MISSING {name}")
