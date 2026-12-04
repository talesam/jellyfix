"""Replace a file in one step, so no reader or crash sees it half written."""

import os
import tempfile
from pathlib import Path


def write_atomically(path: Path, content: bytes):
    """Replace path with content through a temporary file in the same folder.

    The new file is readable by its owner only (mkstemp creates it 0600),
    which config.json relies on for the credentials it holds.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
