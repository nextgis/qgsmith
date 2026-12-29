# SPDX-License-Identifier: GPL-2.0-or-later

import tokenize

INPUT_ERRORS = (
    OSError,
    ValueError,
    SyntaxError,
    LookupError,
    tokenize.TokenError,
    RecursionError,
    RuntimeError,
)
