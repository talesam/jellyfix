"""Replace a file in one step, so no reader or crash sees it half written."""

import os
import tempfile
from pathlib import Path
from typing import Optional


def write_atomically(path: Path, content: bytes, mode: Optional[int] = None):
    """Replace path with content through a temporary file in the same folder.

    Without mode the new file is readable by its owner only (mkstemp creates
    it 0600), which config.json relies on for the credentials it holds.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix='.tmp')
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
