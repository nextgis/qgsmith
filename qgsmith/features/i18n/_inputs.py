import tokenize
from pathlib import Path


def safe(root: Path, file: Path) -> str:
    relative = file.relative_to(root)
    if ".." in relative.parts or not file.resolve().is_relative_to(root):
        raise ValueError(f"Path outside project: {relative}")
    return relative.as_posix()


INPUT_ERRORS = (
    OSError,
    ValueError,
    SyntaxError,
    LookupError,
    tokenize.TokenError,
    RecursionError,
    RuntimeError,
)
