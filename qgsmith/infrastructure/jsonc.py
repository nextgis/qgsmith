# SPDX-License-Identifier: GPL-2.0-or-later

"""JSONC document persistence.

Comments are retained when a document is rewritten. Values are serialized as
regular JSON, which VS Code accepts as JSONC.
"""

import json
from pathlib import Path

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


class JsoncError(ValueError):
    """Raised when a JSONC configuration cannot be parsed as an object."""


class JsoncDocument:
    """Own parsing and atomic serialization of one JSONC object document."""

    def __init__(self, path: Path, writer: AtomicTextWriter | None = None):
        self.path = path
        self._writer = writer or AtomicTextWriter()
        self._comments: tuple[str, ...] = ()

    def read(self) -> dict[str, object]:
        """Load the object, returning an empty object for a missing file."""
        if not self.path.exists():
            return {}
        source = self.path.read_text(encoding="utf-8")
        self._comments = self._comments_in(source)
        content = self._remove_trailing_commas(self._strip_comments(source))
        try:
            data = json.loads(content)
        except json.JSONDecodeError as error:
            raise JsoncError(f"Invalid JSONC in {self.path}") from error
        if not isinstance(data, dict):
            raise JsoncError(
                f"The root value in {self.path} must be an object"
            )
        return data

    def write(self, value: dict[str, object]) -> None:
        """Write JSON which is valid JSONC, atomically."""
        self._writer.write(self.path, self.render(value))

    def render(self, value: dict[str, object]) -> str:
        """Serialize a JSONC document without discarding its comments."""
        prefix = "\n".join(self._comments)
        if prefix:
            prefix = f"{prefix}\n"
        return f"{prefix}{json.dumps(value, indent=2)}\n"

    @staticmethod
    def _comments_in(content: str) -> tuple[str, ...]:
        comments: list[str] = []
        index = 0
        in_string = False
        escaping = False
        while index < len(content):
            index, in_string, escaping = JsoncDocument._comment_character(
                content, comments, index, in_string, escaping
            )
        return tuple(comments)

    @staticmethod
    def _comment_character(
        content: str,
        comments: list[str],
        index: int,
        in_string: bool,
        escaping: bool,
    ) -> tuple[int, bool, bool]:
        character = content[index]
        if in_string:
            if escaping:
                return index + 1, True, False
            if character == "\\":
                return index + 1, True, True
            return index + 1, character != '"', False
        if character == '"':
            return index + 1, True, False
        if content.startswith("//", index):
            return JsoncDocument._line_comment(content, comments, index)
        if content.startswith("/*", index):
            return JsoncDocument._block_comment(content, comments, index)
        return index + 1, False, False

    @staticmethod
    def _line_comment(
        content: str, comments: list[str], index: int
    ) -> tuple[int, bool, bool]:
        end = content.find("\n", index)
        end = len(content) if end < 0 else end
        comments.append(content[index:end])
        return end, False, False

    @staticmethod
    def _block_comment(
        content: str, comments: list[str], index: int
    ) -> tuple[int, bool, bool]:
        end = content.find("*/", index + 2)
        if end < 0:
            raise JsoncError("Unterminated JSONC block comment")
        end += 2
        comments.append(content[index:end])
        return end, False, False

    @staticmethod
    def _strip_comments(content: str) -> str:
        result: list[str] = []
        index = 0
        in_string = False
        escaping = False
        while index < len(content):
            index, in_string, escaping = (
                JsoncDocument._consume_comment_character(
                    content, result, index, in_string, escaping
                )
            )
        return "".join(result)

    @staticmethod
    def _consume_comment_character(
        content: str,
        result: list[str],
        index: int,
        in_string: bool,
        escaping: bool,
    ) -> tuple[int, bool, bool]:
        character = content[index]
        if in_string:
            return JsoncDocument._consume_string_character(
                character, result, index, escaping
            )
        if character == '"':
            result.append(character)
            return index + 1, True, False
        if content.startswith("//", index):
            newline_index = content.find("\n", index)
            return (
                (len(content) if newline_index < 0 else newline_index),
                False,
                False,
            )
        if content.startswith("/*", index):
            return JsoncDocument._consume_block_comment(content, result, index)
        result.append(character)
        return index + 1, False, False

    @staticmethod
    def _consume_string_character(
        character: str, result: list[str], index: int, escaping: bool
    ) -> tuple[int, bool, bool]:
        result.append(character)
        if escaping:
            return index + 1, True, False
        if character == "\\":
            return index + 1, True, True
        return index + 1, character != '"', False

    @staticmethod
    def _consume_block_comment(
        content: str, result: list[str], index: int
    ) -> tuple[int, bool, bool]:
        closing_index = content.find("*/", index + 2)
        if closing_index < 0:
            raise JsoncError("Unterminated JSONC block comment")
        result.extend(
            "\n" for item in content[index : closing_index + 2] if item == "\n"
        )
        return closing_index + 2, False, False

    @staticmethod
    def _remove_trailing_commas(content: str) -> str:
        result: list[str] = []
        index = 0
        in_string = False
        escaping = False
        while index < len(content):
            index, in_string, escaping = (
                JsoncDocument._consume_comma_character(
                    content, result, index, in_string, escaping
                )
            )
        return "".join(result)

    @staticmethod
    def _consume_comma_character(
        content: str,
        result: list[str],
        index: int,
        in_string: bool,
        escaping: bool,
    ) -> tuple[int, bool, bool]:
        character = content[index]
        if in_string:
            return JsoncDocument._consume_string_character(
                character, result, index, escaping
            )
        if character == '"':
            result.append(character)
            return index + 1, True, False
        if character == "," and JsoncDocument._is_trailing_comma(
            content, index
        ):
            return index + 1, False, False
        result.append(character)
        return index + 1, False, False

    @staticmethod
    def _is_trailing_comma(content: str, index: int) -> bool:
        next_index = index + 1
        while next_index < len(content) and content[next_index].isspace():
            next_index += 1
        return next_index < len(content) and content[next_index] in "}]"
