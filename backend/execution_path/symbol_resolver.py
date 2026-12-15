"""Conservative language-neutral symbol resolution for extracted calls."""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import PurePosixPath

from .ast_analyzer import CallSite, ClassSymbol, FileAnalysis, FunctionSymbol


@dataclass(frozen=True)
class Resolution:
    call: CallSite
    target_id: str | None
    confidence: str
    reason: str

    def as_dict(self) -> dict[str, str | int | None]:
        return {
            "caller_id": self.call.caller_id,
            "called_symbol": self.call.called_symbol,
            "file_path": self.call.file_path,
            "line": self.call.line,
            "call_type": self.call.call_type,
            "target_id": self.target_id,
            "confidence": self.confidence,
            "reason": self.reason,
        }


def _module_for_path(path: str) -> str:
    pure = PurePosixPath(path)
    parts = list(pure.parts)
    if parts and parts[-1] == "__init__.py":
        parts.pop()
    else:
        parts[-1] = PurePosixPath(parts[-1]).stem
    return ".".join(parts)


def _candidate_module_paths(module: str, source_path: str, language: str) -> set[str]:
    module = module.strip()
    if not module:
        return set()
    if language == "python":
        current = PurePosixPath(source_path).parent.as_posix()
        leading = len(module) - len(module.lstrip("."))
        remainder = module.lstrip(".").replace(".", "/")
        if leading:
            base = current
            for _ in range(max(0, leading - 1)):
                base = posixpath.dirname(base)
            root = posixpath.normpath(posixpath.join(base, remainder))
        else:
            root = module.replace(".", "/")
        guesses = {root, root + ".py", root + "/__init__.py"}
    else:
        root = posixpath.normpath(posixpath.join(PurePosixPath(source_path).parent.as_posix(), module))
        guesses = {root, root + ".js", root + ".jsx", root + ".ts", root + ".tsx"}
        guesses.update(root + "/index." + ext for ext in ("js", "jsx", "ts", "tsx"))
    return {guess.lstrip("./") for guess in guesses if not guess.startswith("../")}


def _symbol_candidates(functions: list[FunctionSymbol], file_path: str, name: str) -> list[FunctionSymbol]:
    leaf = name.rsplit(".", 1)[-1]
    return [fn for fn in functions if fn.file_path == file_path and (fn.name == leaf or fn.qualified_name == name)]


def _find_import_target(
    caller: FunctionSymbol, called: str, analyses: list[FileAnalysis], symbols: list[FunctionSymbol | ClassSymbol]
) -> FunctionSymbol | ClassSymbol | None:
    file_analysis = next((item for item in analyses if item.source.path == caller.file_path), None)
    if not file_analysis:
        return None
    root = called.split(".", 1)[0]
    imported = file_analysis.imports.get(root)
    if not imported:
        return None
    module, _, imported_name = imported.partition("::")
    suffix = called.split(".", 1)[1] if "." in called else ""
    expected = imported_name if imported_name and imported_name != "*" else (suffix or "")
    if imported_name and imported_name != "*" and suffix:
        expected = suffix
    target_files = _candidate_module_paths(module, caller.file_path, file_analysis.source.language)
    module_suffix = module.replace(".", "/").lstrip("./")
    target_files |= {path for path in (analysis.source.path for analysis in analyses)
                     if _module_for_path(path) == module or path.rsplit(".", 1)[0] == module
                     or path.endswith("/" + module_suffix + ".py")
                     or any(path.endswith("/" + module_suffix + "." + ext) for ext in ("js", "jsx", "ts", "tsx"))}
    candidates = [symbol for symbol in symbols if symbol.file_path in target_files and symbol.name == expected]
    return candidates[0] if len(candidates) == 1 else None


def resolve_calls(analyses: list[FileAnalysis]) -> list[Resolution]:
    """Resolve call sites without joining unrelated functions by name alone."""
    functions = [fn for analysis in analyses for fn in analysis.functions]
    classes = [cls for analysis in analyses for cls in analysis.classes]
    symbols: list[FunctionSymbol | ClassSymbol] = functions + classes
    by_id = {fn.id: fn for fn in functions}
    results: list[Resolution] = []
    for analysis in analyses:
        for call in analysis.calls:
            caller = by_id.get(call.caller_id)
            if caller is None:
                results.append(Resolution(call, None, "unresolved", "caller symbol was not indexed"))
                continue
            called = call.called_symbol.replace("?.", ".")
            if call.call_type == "constructor":
                class_name = called.rsplit(".", 1)[-1]
                constructors = [cls for cls in classes if cls.file_path == call.file_path and cls.name == class_name]
                if len(constructors) == 1:
                    results.append(Resolution(call, constructors[0].id, "exact", "unique same-file class constructor"))
                    continue
            same_file = _symbol_candidates(functions, call.file_path, called)
            qualifier = called.rsplit(".", 1)[0] if "." in called else ""
            if qualifier in {"self", "cls", "this"} and caller.parent_class:
                methods = [fn for fn in same_file if fn.parent_class == caller.parent_class]
                if len(methods) == 1:
                    results.append(Resolution(call, methods[0].id, "exact", "same-class method reference"))
                    continue
            if len(same_file) == 1:
                results.append(Resolution(call, same_file[0].id, "exact", "unique definition in the same file"))
                continue
            if len(same_file) > 1:
                results.append(Resolution(call, None, "unresolved", "multiple same-file definitions match"))
                continue
            imported = _find_import_target(caller, called, analyses, symbols)
            if imported:
                if isinstance(imported, ClassSymbol):
                    call.call_type = "constructor"
                confidence = "exact" if isinstance(imported, ClassSymbol) and call.call_type == "constructor" else "high"
                results.append(Resolution(call, imported.id, confidence, "matched an imported symbol in its module"))
                continue
            # Qualified module path, e.g. auth.verify_password().
            if "." in called:
                module_alias, _, name = called.partition(".")
                module_candidates = [
                    fn for fn in functions
                    if fn.name == name and (
                        _module_for_path(fn.file_path).endswith(module_alias)
                        or fn.file_path.rsplit("/", 1)[-1].startswith(module_alias + ".")
                    )
                ]
                if len(module_candidates) == 1:
                    module_target = module_candidates[0]
                    results.append(Resolution(call, module_target.id, "heuristic", "qualified module suffix matched one definition"))
                    continue
            # Never connect a bare identifier to a different module on name alone.
            results.append(Resolution(call, None, "unresolved", "no unambiguous same-file or imported definition"))
    return results


def resolve_named_handler(name: str, file_path: str, analyses: list[FileAnalysis]) -> FunctionSymbol | None:
    """Resolve an extracted route callback within its declaring file only."""
    if not name:
        return None
    functions = [fn for analysis in analyses for fn in analysis.functions]
    candidates = _symbol_candidates(functions, file_path, name)
    return candidates[0] if len(candidates) == 1 else None
