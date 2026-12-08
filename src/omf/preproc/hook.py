"""External preprocessor entry point for cobc -preprocess, when the hook exists.

Usage: python -m omf.preproc.hook SOURCE.cbl
Writes compiler-intermediate COBOL to stdout. Does not modify SOURCE.cbl.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from omf.preproc.engine import PreprocessorEngine


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        data = sys.stdin.read()
        result = PreprocessorEngine().preprocess(data, source_path="<stdin>")
        sys.stdout.write(result.text)
        return 0
    path = Path(args[0])
    text = path.read_text(encoding="latin-1")
    result = PreprocessorEngine().preprocess(text, source_path=str(path))
    sys.stdout.write(result.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
