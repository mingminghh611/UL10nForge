"""Static security audit for UL10nForge (Python AST + C# plugins + Web frontend).

Exits 0 only when ZERO static security findings remain.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_FORBIDDEN_PY_CALLS = frozenset({"eval", "exec", "compile", "__import__"})
_FORBIDDEN_PY_MODULES = frozenset({"pickle", "cPickle", "marshal", "shelve"})
_FORBIDDEN_OS_ATTRS = frozenset({"system", "popen"})
_SECRET_RE = re.compile(r"(?:sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,})")
_PS_LITERAL_RE = re.compile(r"\b(?:powershell(?:\.exe)?|-encodedcommand|-enc\b)\b", re.IGNORECASE)


def audit_python_file(path: Path) -> list[str]:
    findings: list[str] = []
    rel = path.relative_to(ROOT).as_posix()
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _FORBIDDEN_PY_MODULES:
                    findings.append(f"{rel}:{node.lineno}: forbidden unsafe serialization import `{alias.name}`")
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[0] in _FORBIDDEN_PY_MODULES:
                findings.append(f"{rel}:{node.lineno}: forbidden unsafe serialization import `{node.module}`")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SECRET_RE.search(node.value):
                findings.append(f"{rel}:{node.lineno}: potential hardcoded secret literal")
            if _PS_LITERAL_RE.search(node.value):
                findings.append(f"{rel}:{node.lineno}: forbidden PowerShell invocation literal")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _FORBIDDEN_PY_CALLS:
                findings.append(f"{rel}:{node.lineno}: forbidden dynamic code execution `{fn.id}()`")
            elif isinstance(fn, ast.Attribute):
                if isinstance(fn.value, ast.Name) and fn.value.id == "os" and fn.attr in _FORBIDDEN_OS_ATTRS:
                    findings.append(f"{rel}:{node.lineno}: forbidden shell call `os.{fn.attr}()`")
                if fn.attr in ("run", "Popen", "call", "check_call", "check_output"):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            findings.append(f"{rel}:{node.lineno}: forbidden `shell=True` in subprocess call")
                if fn.attr == "load" and isinstance(fn.value, ast.Name) and fn.value.id == "yaml":
                    findings.append(f"{rel}:{node.lineno}: unsafe `yaml.load()` (use safe_load)")
                if fn.attr in ("execute", "executescript") and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.JoinedStr):
                        findings.append(f"{rel}:{node.lineno}: SQL `{fn.attr}()` uses f-string interpolation")
                    elif isinstance(arg0, ast.BinOp) and isinstance(arg0.op, ast.Mod):
                        findings.append(f"{rel}:{node.lineno}: SQL `{fn.attr}()` uses `%` formatting")
                    elif isinstance(arg0, ast.Call) and isinstance(arg0.func, ast.Attribute) and arg0.func.attr == "format":
                        findings.append(f"{rel}:{node.lineno}: SQL `{fn.attr}()` uses `.format()`")
    return findings


def audit_csharp_file(path: Path) -> list[str]:
    findings: list[str] = []
    rel = path.relative_to(ROOT).as_posix()
    lines = path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        if "Process.Start" in line:
            findings.append(f"{rel}:{idx}: forbidden `Process.Start` in game plugin")
        if "new StackFrame(4)" in line:
            findings.append(f"{rel}:{idx}: unsafe fixed-depth `new StackFrame(4)`")
        if "new object[] { true, true }" in line:
            findings.append(f"{rel}:{idx}: unsafe ForceMeshUpdate(true, true) recursive rebuild call")
        if "WebClient" in line and "DownloadFile" in line:
            findings.append(f"{rel}:{idx}: forbidden remote file download in game plugin")
    return findings


def audit_web_file(path: Path) -> list[str]:
    findings: list[str] = []
    rel = path.relative_to(ROOT).as_posix()
    lines = path.read_text(encoding="utf-8").splitlines()
    if path.suffix.lower() == ".html":
        for idx, line in enumerate(lines, start=1):
            if re.search(r"\bon(?:click|error|load|change|input|submit)\s*=", line, re.IGNORECASE):
                findings.append(f"{rel}:{idx}: inline HTML event handler violates strict CSP")
            if re.search(r"<script(?![^>]*\bsrc=)", line, re.IGNORECASE):
                findings.append(f"{rel}:{idx}: inline <script> violates strict CSP")
    elif path.suffix.lower() == ".js":
        for idx, line in enumerate(lines, start=1):
            if re.search(r"\b(?:eval|Function)\s*\(|document\.write\s*\(", line):
                findings.append(f"{rel}:{idx}: unsafe dynamic JS execution sink")
    return findings


def run_audit() -> list[str]:
    findings: list[str] = []
    py_files = [ROOT / "main.py", *sorted((ROOT / "ul10n").rglob("*.py"))]
    for p in py_files:
        if p.is_file():
            findings.extend(audit_python_file(p))
    for p in sorted((ROOT / "ul10n" / "plugins").rglob("*.cs")):
        findings.extend(audit_csharp_file(p))
    web_dir = ROOT / "ul10n" / "web"
    if web_dir.is_dir():
        for p in sorted(web_dir.iterdir()):
            if p.suffix.lower() in (".html", ".js"):
                findings.extend(audit_web_file(p))
    return findings


def main() -> int:
    findings = run_audit()
    if findings:
        print(f"[FAIL] Found {len(findings)} static security issue(s):")
        for f in findings:
            print("  -", f)
        return 1
    print("[PASS] Static security audit clean: 0 issues across Python, C#, and Web assets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
