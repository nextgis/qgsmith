# SPDX-License-Identifier: GPL-2.0-or-later

from qgsmith.features.forms.compiler import compile_forms
from qgsmith.features.i18n.checks.project import analyze_command
from qgsmith.features.i18n.compilation.compiler import Delivery
from qgsmith.features.i18n.model import Analysis, Location
from qgsmith.features.project.context import ProjectContext


def check_translation_release(
    project: ProjectContext, *, strict: bool = False
) -> Analysis:
    """Analyze and verify the whole release without publishing any files.

    Return an incomplete analysis unchanged. On compilation or release policy
    failure, add I18N013 to the same analysis so callers retain its findings.
    """
    result = analyze_command(
        project, "check", None, None, strict=strict, locations=None
    )
    if not result.complete:
        return result
    try:
        Delivery.prepare(result).compile(project, release=True)
        compile_forms(project, result.forms)
    except (ValueError, OSError, SyntaxError) as error:
        result.issue(
            "I18N013",
            Location("pyproject.toml"),
            str(error),
            "Check release coverage, original ID texts and Qt tools.",
        )
    return result
