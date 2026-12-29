# SPDX-License-Identifier: GPL-2.0-or-later

import pytest
from markdown_it import MarkdownIt
from packaging.version import Version

from qgsmith.features.project.changelog import Changelog, Section


def test_parse_keeps_only_each_release_body_and_its_references():
    text = """# Changelog

All notable changes are documented here.

## [Unreleased]

<!-- Add notes before the next release. -->

## [2.0.0] - 2024-02-29

### Добавлено

- **Support** for [profiles][guide] and the [FAQ].
  - See [details](https://example.test/details).

## [2.0.0-rc.1] - 2024-02-20

Initial preview. See [migration][guide] and [FAQ][].

## [1.9.9] - 2024-01-30

- Fix an issue.

[Unreleased]: https://example.test/unreleased
[2.0.0]: https://example.test/2.0.0
[guide]: https://example.test/profiles
  "Profile guide"
[faq]: https://example.test/faq
[unused]: https://example.test/unused
"""

    changelog = Changelog.parse(text)

    assert list(changelog.versions) == [
        Version("2.0.0"),
        Version("2.0.0rc1"),
        Version("1.9.9"),
    ]
    assert changelog.unreleased == Section(
        "", "<!-- Add notes before the next release. -->", ""
    )
    assert changelog.versions[Version("2.0")] == Section(
        date="2024-02-29",
        markdown=(
            "### Добавлено\n\n"
            "- **Support** for [profiles][guide] and the [FAQ].\n"
            "  - See [details](https://example.test/details).\n\n"
            "[guide]: https://example.test/profiles\n"
            '  "Profile guide"\n'
            "[faq]: https://example.test/faq"
        ),
        plain=(
            "Добавлено:\n• Support for profiles and the FAQ.\n  ◦ See details."
        ),
    )
    preview = changelog.versions[Version("2.0rc1")]
    html = MarkdownIt().render(preview.markdown)
    assert 'href="https://example.test/profiles"' in html
    assert 'href="https://example.test/faq"' in html
    assert preview.plain == "Initial preview. See migration and FAQ."
    assert changelog.versions[Version("1.9.9")].markdown == "- Fix an issue."


def test_plain_preserves_paragraphs_and_escapes_text_for_qgis():
    changelog = Changelog.parse(
        "## [3.0] - 2025-01-01\n\n"
        "### Fixes:\n\n"
        "Use `x < y` &amp; a <b>safe</b> label.\n"
        "Wrapped line.\n\n"
        '\\<name> and "quotes".\n\n'
        "1. First item\n"
        "   - Nested item\n\n"
        "2. Second item\n\n"
        "   Another paragraph.\n\n"
        "<!-- Private notes. -->\n\n"
        "### Changed\n\n"
        "![An image][icon]\n\n"
        "[icon]: https://example.test/icon.png\n"
    )

    assert changelog.versions[Version("3.0")].plain == (
        "Fixes:\n"
        "Use x &lt; y &amp; a safe label. Wrapped line.\n\n"
        "&lt;name&gt; and &quot;quotes&quot;.\n\n"
        "• First item\n"
        "  ◦ Nested item\n"
        "• Second item\n\n"
        "  Another paragraph.\n\n"
        "Changed:\n"
        "An image"
    )


def test_markdown_parser_ignores_headings_and_definitions_in_code():
    text = (
        "\ufeff## [1!2.0rc1+build] - 2024-12-30\r\n\r\n"
        "See [help].\r\n\r\n"
        "```markdown\r\n"
        "## [9.0] - 2025-01-01\r\n"
        "[help]: /code\r\n"
        "```\r\n\r\n"
        "> ## A quoted heading\r\n\r\n"
        "[help]: /real\r\n"
    )

    result = Changelog.parse(text)

    assert result.unreleased is None
    assert list(result.versions) == [Version("1!2.0rc1+build")]
    release = result.versions[Version("1!2.0rc1+build")]
    assert "[help]: /code\n```" in release.markdown
    assert 'href="/real"' in MarkdownIt().render(release.markdown)
    assert release.plain.startswith("See help.\n\n## [9.0] - 2025-01-01")


def test_standalone_references_survive_a_duplicate_and_an_unclosed_fence():
    result = Changelog.parse(
        "> [guide]: /first\n\n"
        "## [2.0] - 2025-01-01\n\n"
        "See [the guide][guide].\n\n"
        "> [guide]: /duplicate\n\n"
        "## [1.0] - 2024-01-01\n\n"
        "See [guide].\n\n"
        "```text\ncontent\n"
    )
    for section in result.versions.values():
        assert 'href="/first"' in MarkdownIt().render(section.markdown)


@pytest.mark.parametrize("heading", ["## [Unreleased]", "## Unreleased"])
def test_allows_only_unreleased_and_it_may_be_empty(heading):
    assert Changelog.parse(f"# Changelog\n\n{heading}\n") == Changelog(
        versions={}, unreleased=Section("", "", "")
    )


def test_unreleased_category_placeholders_have_no_plain_notes():
    result = Changelog.parse("## [Unreleased]\n\n### Changed\n\n### Fixed\n")

    assert result.unreleased == Section("", "### Changed\n\n### Fixed", "")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# Changelog\n\nNo releases", "no release"),
        ("## 1.0 - 2024-01-01\n\nNotes", "expected"),
        ("[1.0] - 2024-01-01\n---\n\nNotes", "expected"),
        ("## [cat] - 2024-01-01\n\nNotes", "invalid version"),
        ("## [1.0] - 2024-1-01\n\nNotes", "YYYY-MM-DD"),
        ("## [1.0] - 2025-02-29\n\nNotes", "invalid date"),
        ("## [1.0] - 2024-01-01\n", "empty release"),
        (
            "## [1.0] - 2024-01-01\n\n### Fixed\n\n<!-- TODO -->\n",
            "empty release",
        ),
        ("## [1.0] - 2024-01-01\n\n[1.0]: /release\n", "empty release"),
        (
            "## [1.0] - 2024-01-01\n\nFix\n\n## [1.0.0] - 2024-01-01\n\nFix",
            "duplicate version",
        ),
        (
            "## [1.0rc1] - 2024-01-01\n\nFix\n\n## [1.0] - 2024-01-01\n\nFix",
            "versions must descend",
        ),
        ("## [1.0] - 2024-01-01\n\nFix\n\n## [Unreleased]", "must be first"),
        ("## [Unreleased]\n\n## [Unreleased]", "must be first"),
    ],
)
def test_invalid_changelog(text, message):
    with pytest.raises(ValueError, match=message):
        Changelog.parse(text)
