import ast
from pathlib import Path

PKG = Path(__file__).parent.parent / "src" / "chicago_data_analyst"
FORBIDDEN = ("chicago_data_analyst.cloud", "google", "starlette", "uvicorn")


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def test_public_code_never_imports_cloud_or_cloud_libraries():
    offenders = []
    for path in PKG.rglob("*.py"):
        if "cloud" in path.relative_to(PKG).parts:
            continue
        for mod in _imports(path):
            if any(mod == f or mod.startswith(f + ".") for f in FORBIDDEN):
                offenders.append(f"{path.relative_to(PKG)} imports {mod}")
    assert offenders == []
