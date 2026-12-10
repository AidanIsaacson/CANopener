"""Every test file is in exactly one batch (tests/conftest.py), so a batch run is complete for its part."""

import glob
import os

from conftest import BATCH_OF, BATCHES


def test_every_test_file_is_in_one_batch():
    here = os.path.dirname(os.path.abspath(__file__))
    files = {os.path.basename(f) for f in glob.glob(os.path.join(here, "test_*.py"))}
    listed = [f"test_{name}.py" for _, names in BATCHES.values() for name in names.split()]
    assert sorted(files - set(BATCH_OF)) == [], "add these to a batch in tests/conftest.py"
    assert sorted(set(BATCH_OF) - files) == [], "these are in a batch but no longer exist"
    assert len(listed) == len(set(listed)), "a file is in two batches"
