#!/usr/bin/env python3
"""Fail when repository text files contain forbidden punctuation.

The script enforces two writing rules:

* No text file may contain an em dash or an en dash.
* No Markdown file, code comment, or Python docstring may contain a semicolon.

With no arguments it checks every file that git tracks, plus untracked files that git
does not ignore. Pass file paths to check only those files, as pre-commit does.

The dash characters are written as unicode escapes so that this script does not flag
itself.
"""

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DASHES = {
    "\u2014": "em dash (U+2014)",
    "\u2013": "en dash (U+2013)",
}
SEMICOLON = ";"

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
PYTHON_SUFFIXES = frozenset({".py", ".pyi"})
HASH_COMMENT_SUFFIXES = frozenset(
    {".bash", ".cfg", ".hcl", ".mk", ".sh", ".tf", ".tfvars", ".toml", ".yaml", ".yml"},
)
HASH_COMMENT_NAMES = frozenset(
    {
        ".dockerignore",
        ".editorconfig",
        ".env.example",
        ".gitattributes",
        ".gitignore",
        ".helmignore",
        "Containerfile",
        "Dockerfile",
        "Makefile",
        "terraform.tfvars.example",
    },
)
GO_TEMPLATE_SUFFIXES = frozenset({".tpl", ".yaml", ".yml"})

# Matches Go template comments such as {{/* text */}} and {{- /* text */ -}}.
GO_TEMPLATE_COMMENT = re.compile(r"\{\{-?\s*/\*(?P<body>.*?)\*/\s*-?\}\}", re.DOTALL)

# Characters after which a quote character opens a quoted string in hash comment files.
QUOTE_OPENERS = frozenset(" \t=:[{(,")


@dataclass(frozen=True, order=True)
class Violation:
    """A single forbidden character found in a file."""

    path: str
    line: int
    column: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}:{self.column}: {self.message}"


@dataclass(frozen=True)
class Segment:
    """A piece of a file that must not contain a semicolon."""

    text: str
    line: int
    column: int
    kind: str


def list_repository_files() -> list[str]:
    """Return files tracked by git plus untracked files that git does not ignore."""
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted({name for name in result.stdout.split("\0") if name})


def read_text(path: Path) -> str | None:
    """Return the file content as text, or None for binary and non UTF-8 files."""
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def comment_style(path: Path, text: str) -> str | None:
    """Return how semicolons are checked in this file, or None to skip that check."""
    suffix = path.suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in PYTHON_SUFFIXES:
        return "python"
    if suffix in HASH_COMMENT_SUFFIXES or path.name in HASH_COMMENT_NAMES:
        return "hash"
    if path.name.startswith(("Dockerfile.", "Containerfile.")):
        return "hash"
    first_line = text.split("\n", 1)[0]
    if first_line.startswith("#!"):
        return "python" if "python" in first_line else "hash"
    return None


def find_dashes(display: str, text: str) -> Iterator[Violation]:
    """Yield a violation for every em dash and en dash in the text."""
    for line_number, line in enumerate(text.split("\n"), start=1):
        for column, char in enumerate(line, start=1):
            name = FORBIDDEN_DASHES.get(char)
            if name is not None:
                yield Violation(display, line_number, column, f"{name} is not allowed")


def find_semicolons(display: str, segment: Segment) -> Iterator[Violation]:
    """Yield a violation for every semicolon inside a segment."""
    line = segment.line
    column = segment.column
    for char in segment.text:
        if char == SEMICOLON:
            yield Violation(display, line, column, f"semicolon is not allowed in {segment.kind}")
        if char == "\n":
            line += 1
            column = 1
        else:
            column += 1


def markdown_segments(text: str) -> Iterator[Segment]:
    """Treat the whole Markdown file as one segment."""
    yield Segment(text, 1, 1, "Markdown")


def byte_offset_to_column(line: str, offset: int) -> int:
    """Convert a UTF-8 byte offset reported by ast into a one based column."""
    return len(line.encode("utf-8")[:offset].decode("utf-8", errors="ignore")) + 1


def python_segments(text: str) -> Iterator[Segment]:
    """Yield every comment and docstring in Python source."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        tree = ast.parse(text)
    except (SyntaxError, tokenize.TokenError):
        yield from hash_segments(text)
        return

    for token in tokens:
        if token.type == tokenize.COMMENT:
            yield Segment(token.string, token.start[0], token.start[1] + 1, "a comment")

    lines = text.split("\n")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not node.body:
            continue
        first = node.body[0]
        if not (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            continue
        source = ast.get_source_segment(text, first.value)
        if source is None:
            continue
        line = first.value.lineno
        column = byte_offset_to_column(lines[line - 1], first.value.col_offset)
        yield Segment(source, line, column, "a docstring")


def hash_comment_start(line: str) -> int | None:
    """Return the index where a hash comment starts on a line, or None.

    A hash starts a comment at the beginning of a line or after whitespace, outside of a
    quoted string. This matches shell, YAML, TOML, and Makefile comment syntax closely
    enough to avoid false positives on values such as URL fragments and color codes.
    """
    quote: str | None = None
    index = 0
    while index < len(line):
        char = line[index]
        previous = line[index - 1] if index > 0 else " "
        if quote is not None:
            if char == "\\" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'" and previous in QUOTE_OPENERS:
            quote = char
        elif char == "#" and previous in " \t":
            return index
        index += 1
    return None


def hash_segments(text: str) -> Iterator[Segment]:
    """Yield every hash comment in shell, YAML, TOML, Makefile, and similar files."""
    for line_number, line in enumerate(text.split("\n"), start=1):
        start = hash_comment_start(line)
        if start is not None:
            yield Segment(line[start:], line_number, start + 1, "a comment")


def go_template_segments(text: str) -> Iterator[Segment]:
    """Yield every Go template comment, as used in Helm charts."""
    for match in GO_TEMPLATE_COMMENT.finditer(text):
        start = match.start("body")
        line = text.count("\n", 0, start) + 1
        column = start - (text.rfind("\n", 0, start) + 1) + 1
        yield Segment(match.group("body"), line, column, "a template comment")


def semicolon_segments(path: Path, text: str) -> Iterator[Segment]:
    """Yield the parts of a file that must not contain a semicolon."""
    style = comment_style(path, text)
    if style == "markdown":
        yield from markdown_segments(text)
    elif style == "python":
        yield from python_segments(text)
    elif style == "hash":
        yield from hash_segments(text)
    if path.suffix.lower() in GO_TEMPLATE_SUFFIXES:
        yield from go_template_segments(text)


def check_file(path: Path, display: str) -> list[Violation]:
    """Return all violations in one file."""
    text = read_text(path)
    if text is None:
        return []
    violations = list(find_dashes(display, text))
    for segment in semicolon_segments(path, text):
        violations.extend(find_semicolons(display, segment))
    return violations


def resolve_targets(paths: Sequence[str]) -> list[tuple[Path, str]]:
    """Return each file to check with the name used to report it."""
    if paths:
        return [(Path(name), name) for name in paths]
    return [(REPO_ROOT / name, name) for name in list_repository_files()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Fail if text files contain an em dash or en dash, or if Markdown files, "
            "code comments, or docstrings contain a semicolon."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Files to check. Defaults to every file git tracks or does not ignore.",
    )
    args = parser.parse_args(argv)

    try:
        targets = resolve_targets(args.paths)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"check_style: could not list repository files: {error}", file=sys.stderr)
        return 2

    violations: list[Violation] = []
    checked = 0
    for path, display in targets:
        if path.is_symlink() or not path.is_file():
            continue
        checked += 1
        violations.extend(check_file(path, display))

    for violation in sorted(violations):
        print(violation)

    if violations:
        print(f"Found {len(violations)} style violation(s) in {checked} file(s).")
        return 1
    print(f"Checked {checked} file(s). No style violations found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
