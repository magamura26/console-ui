"""The fixed token vocabulary of console_ui.syntax (``docs/guide/en/programmer/syntax-files.md``). Definition files may use only these names. A dotted
name falls back to its parent when a theme has no colour for it
(``string.escape`` -> ``string``). Widgets see them as roles ``"syn." + name``."""

TOKENS = (
    "comment", "comment.doc",
    "keyword", "keyword.control",
    "builtin", "type", "function", "class", "constant",
    "number", "string", "string.escape", "regex",
    "operator", "punctuation", "variable", "property",
    "tag", "attribute",
    "heading", "emphasis", "strong", "link", "code",
    "inserted", "deleted", "changed",
    "meta", "label", "error",
)

TOKEN_SET = frozenset(TOKENS)

ROLE_PREFIX = "syn."


def parent(token):
    """``"string.escape"`` -> ``"string"``; a top-level name -> None."""
    i = token.rfind(".")
    return token[:i] if i > 0 else None


def role(token):
    """Token name -> widget role name (``"syn.keyword"``)."""
    return ROLE_PREFIX + token
