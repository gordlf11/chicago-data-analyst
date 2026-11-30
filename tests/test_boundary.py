import ast
from pathlib import Path

PKG = Path(__file__).parent.parent / "src" / "chicago_data_analyst"
FORBIDDEN = ("chicago_data_analyst.cloud", "google", "starlette", "uvicorn")
HTTP_LIBRARIES = ("starlette", "uvicorn")
# The one public module that serves MCP over HTTP; both libraries arrive with `mcp` itself.
HTTP_SERVER = PKG / "http_server.py"


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def _matches(mod: str, prefixes: tuple[str, ...]) -> bool:
    return any(mod == f or mod.startswith(f + ".") for f in prefixes)


def test_public_code_never_imports_cloud_or_cloud_libraries():
    offenders = []
    for path in PKG.rglob("*.py"):
        if "cloud" in path.relative_to(PKG).parts:
            continue
        forbidden = tuple(f for f in FORBIDDEN if f not in HTTP_LIBRARIES) if path == HTTP_SERVER else FORBIDDEN
        for mod in _imports(path):
            if _matches(mod, forbidden):
                offenders.append(f"{path.relative_to(PKG)} imports {mod}")
    assert offenders == []


def test_only_the_http_server_imports_starlette_or_uvicorn():
    importers = {
        path.relative_to(PKG).as_posix()
        for path in PKG.rglob("*.py")
        if "cloud" not in path.relative_to(PKG).parts and any(_matches(m, HTTP_LIBRARIES) for m in _imports(path))
    }
    assert importers == {"http_server.py"}
