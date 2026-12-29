"""ADR 0012 kept the bytes on `documents` because queries that do not name the
column do not read them. This holds that to one module.
"""

import ast
import re
from pathlib import Path

import rag_ingestion.infrastructure.postgres as postgres

# `content_hash` does not match: `_` is a word character. A bare or qualified
# `*` is refused too, because it reads the column without naming it.
_READS_CONTENT = re.compile(r"\bcontent\b|SELECT\s+\*|\.\*", re.IGNORECASE)


def _queries(module: Path) -> list[str]:
    return [
        node.value
        for node in ast.walk(ast.parse(module.read_text()))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.lstrip().startswith(("SELECT", "WITH"))
    ]


def test_only_the_content_reader_selects_content() -> None:
    modules = Path(postgres.__path__[0]).glob("*.py")

    readers = {
        module.name
        for module in modules
        if any(_READS_CONTENT.search(query) for query in _queries(module))
    }

    assert readers == {"document_content_reader.py"}
