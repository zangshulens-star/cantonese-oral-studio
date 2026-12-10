"""Generic open-source security hygiene and launcher hardening tests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        "node_modules",
        ".data",
        "__pycache__",
        ".pytest_cache",
        ".git",
    }
)

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".css",
        ".html",
        ".json",
        ".toml",
        ".lock",
        ".md",
        ".txt",
        ".ps1",
        ".sh",
        ".example",
        ".yml",
        ".yaml",
    }
)

FORBIDDEN_RUNTIME_FILENAMES: frozenset[str] = frozenset({".env"})
FORBIDDEN_RUNTIME_SUFFIXES: frozenset[str] = frozenset({".token", ".key", ".pem"})

# Explicit synthetic marker allowed solely inside tests/ when testing secret redaction.
SYNTHETIC_TEST_MARKER = "SYNTHETIC_TEST_"

SECRET_AND_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI-style API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("GitHub personal access token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("Raw Bearer token", re.compile(r"\bBearer [A-Za-z0-9._-]{16,}")),
    (
        "Hardcoded personal home path",
        re.compile(r"(?i)(?:[A-Z]:\\Users\\|/Users/|/home/)[A-Za-z0-9._-]+"),
    ),
)


def _iter_scannable_files() -> list[Path]:
    """Return all tracked text files, BOTH lockfiles (uv.lock & package-lock.json), and frontend/dist/."""
    files: list[Path] = []
    for path in REPO_ROOT.rglob("*"):
        rel_parts = path.relative_to(REPO_ROOT).parts
        if any(part in EXCLUDED_DIRS for part in rel_parts):
            continue
        if not path.is_file():
            continue
        if (
            path.name in {".gitignore", ".env.example", "LICENSE", "uv.lock", "package-lock.json"}
            or path.suffix.lower() in TEXT_EXTENSIONS
        ):
            files.append(path)
    return sorted(files)


def _is_allowed_synthetic_match(rel_posix: str, matched_text: str) -> bool:
    return rel_posix.startswith("tests/") and SYNTHETIC_TEST_MARKER in matched_text


def test_oss_release_generic_secret_path_and_runtime_file_hygiene() -> None:
    """Assert ZERO leaked keys/tokens, personal home paths, or forbidden runtime files."""
    # 1. Forbidden runtime directories and files must not exist anywhere in the release tree
    assert not (REPO_ROOT / ".data").exists(), ".data/ runtime directory must not exist in OSS release"
    assert not (REPO_ROOT / ".env").exists(), "Real .env file must not exist in OSS release"

    forbidden_files: list[str] = []
    for path in REPO_ROOT.rglob("*"):
        rel_path = path.relative_to(REPO_ROOT)
        if any(part in EXCLUDED_DIRS for part in rel_path.parts):
            continue
        if not path.is_file():
            continue
        rel = rel_path.as_posix()
        if path.name in FORBIDDEN_RUNTIME_FILENAMES or path.suffix.lower() in FORBIDDEN_RUNTIME_SUFFIXES:
            forbidden_files.append(rel)
    assert not forbidden_files, "Forbidden runtime/secret files found:\n" + "\n".join(forbidden_files)

    # 2. Scan all source/config/doc files, BOTH lockfiles, and frontend/dist/ (when present)
    scan_targets = _iter_scannable_files()
    rel_set = {p.relative_to(REPO_ROOT).as_posix() for p in scan_targets}
    assert len(scan_targets) >= 20, "Expected at least 20 scannable files in OSS release."
    assert "uv.lock" in rel_set, "uv.lock must be included in the hygiene scan."
    assert "frontend/package-lock.json" in rel_set, (
        "frontend/package-lock.json must be included in the hygiene scan."
    )

    violations: list[str] = []
    for file_path in scan_targets:
        rel = file_path.relative_to(REPO_ROOT).as_posix()
        content = file_path.read_text(encoding="utf-8", errors="strict")
        for label, pattern in SECRET_AND_PATH_PATTERNS:
            for match in pattern.finditer(content):
                matched = match.group(0)
                if _is_allowed_synthetic_match(rel, matched):
                    continue
                violations.append(f"{rel}: matched {label} ({matched!r})")

    assert not violations, "OSS hygiene violations found:\n" + "\n".join(violations)


def test_start_sh_lf_endings_strict_ports_ipv6_and_remote_gate(tmp_path: Path) -> None:
    """Verify start.sh uses LF, strict decimal port parsing, IPv6 bracketing, and --allow-remote gate."""
    start_sh = REPO_ROOT / "start.sh"
    raw_bytes = start_sh.read_bytes()
    assert b"\r" not in raw_bytes, "start.sh must use LF line endings only (0 CR/CRLF)"
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "start.sh must not contain a UTF-8 BOM"

    text = raw_bytes.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert 'if [[ $# -lt 2 ]]; then' in text
    assert "--allow-remote" in text
    assert "is_loopback_host()" in text
    assert "parse_port_strict()" in text
    assert "10#$stripped" in text
    assert '0.0.0.0|"::"|"[::]"' in text
    assert 'BROWSE_HOST="127.0.0.1"' in text
    assert 'BROWSE_HOST="[${BROWSE_HOST}]"' in text
    assert "http://${BROWSE_HOST}:${PORT}" in text
    assert "read_dotenv_port()" in text
    assert not re.search(r"(^|\s)(source|\.)\s+[^\n]*\.env", text)
    assert "eval " not in text

    # Execute behavioral checks whenever a working bash binary is available
    bash_exe = shutil.which("bash")
    if not bash_exe:
        return
    probe = subprocess.run(
        [bash_exe, "-c", "printf ok"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "ok":
        return

    # 1. Reject non-loopback host without --allow-remote
    res_remote = subprocess.run(
        [bash_exe, str(start_sh), "--host", "0.0.0.0"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_remote.returncode == 1
    assert "--allow-remote" in res_remote.stderr

    # 2. Reject invalid / empty / out-of-range / overflow explicit --port values
    for bad_port in ("", "0", "65536", "999999999999999999999", "abc", "-5"):
        res_bad = subprocess.run(
            [bash_exe, str(start_sh), "--port", bad_port],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_bad.returncode == 1, f"Expected start.sh --port {bad_port!r} to fail"

    # 3. Reject invalid PORT env var loudly
    bad_env = {**os.environ, "PORT": "notaport"}
    res_env = subprocess.run(
        [bash_exe, str(start_sh)],
        env=bad_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_env.returncode == 1

    # 4. Verify base-10 decimal parsing (08765 -> 8765), tab inline comment, and IPv6 bracketing logic
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text('export PORT="08765" # decimal with leading zero\n', encoding="utf-8")
    tab_dotenv = tmp_path / "tab.env"
    tab_dotenv.write_text("PORT=9123\t# tab comment\n", encoding="utf-8")
    func_check = subprocess.run(
        [
            bash_exe,
            "-c",
            (
                f"source <(sed -n '/^is_loopback_host()/,/^while /p' '{start_sh.as_posix()}' | sed '$d'); "
                f"p1=$(parse_port_strict '08765' '--port'); "
                f"p2=$(read_dotenv_port '{dotenv_file.as_posix()}'); "
                f"p3=$(read_dotenv_port '{tab_dotenv.as_posix()}'); "
                f"is_loopback_host '::1' && lb1=1 || lb1=0; "
                f"is_loopback_host '192.168.1.5' && lb2=1 || lb2=0; "
                f"printf '%s,%s,%s,%s,%s' \"$p1\" \"$p2\" \"$p3\" \"$lb1\" \"$lb2\""
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert func_check.returncode == 0, func_check.stderr
    assert func_check.stdout.strip() == "8765,8765,9123,1,0"


def test_start_ps1_ast_exitcode_guards_strict_ports_ipv6_and_remote_gate(tmp_path: Path) -> None:
    """Verify start.ps1 parses cleanly, guards $LASTEXITCODE, validates ports/IPv6, and enforces -AllowRemote."""
    start_ps1 = REPO_ROOT / "start.ps1"
    ps_text = start_ps1.read_text(encoding="utf-8")

    # Verify $LASTEXITCODE guards after uv sync, npm install, and npm run build
    for cmd_snippet in ("& uv sync", "& npm install", "& npm run build"):
        idx = ps_text.find(cmd_snippet)
        assert idx != -1, f"start.ps1 missing {cmd_snippet}"
        after = ps_text[idx : idx + 160]
        assert "if ($LASTEXITCODE -ne 0)" in after, (
            f"start.ps1 must check $LASTEXITCODE immediately after {cmd_snippet}"
        )

    assert "[switch]$AllowRemote" in ps_text
    assert "[int64]::TryParse" in ps_text
    assert not re.search(r"Invoke-Expression|\biex\b", ps_text, re.IGNORECASE)

    pwsh_exe = shutil.which("powershell") or shutil.which("pwsh")
    if sys.platform != "win32" or not pwsh_exe:
        pytest.skip("PowerShell runtime not available on this platform")

    marker_file = tmp_path / "must_not_exist.txt"
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        f"# comment line\n"
        f"INJECTION=$(Set-Content -Path '{marker_file}' -Value 'pwned')\n"
        f'export PORT="9123" # inline comment\n',
        encoding="utf-8",
    )

    quoted_dotenv = tmp_path / "quoted.env"
    quoted_dotenv.write_text("PORT='9456'\n", encoding="utf-8")

    tab_dotenv = tmp_path / "tab.env"
    tab_dotenv.write_text("PORT=9123\t# tab comment\n", encoding="utf-8")

    overflow_dotenv = tmp_path / "overflow.env"
    overflow_dotenv.write_text("PORT=99999999999999999999999\n", encoding="utf-8")

    missing_dotenv = tmp_path / "missing.env"

    ps_script = f"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{start_ps1}', [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) {{
    $errors | ForEach-Object {{ Write-Error $_.Message }}
    exit 2
}}
$funcs = $ast.FindAll({{ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $true)
foreach ($fn in $funcs) {{
    . ([scriptblock]::Create($fn.Extent.Text))
}}
$r_cli = Resolve-StudioPort -CliPort '09999' -CliPortProvided $true -EnvPort '8888' -EnvPortProvided $true -DotenvPath '{dotenv_file}'
$r_env = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '8888' -EnvPortProvided $true -DotenvPath '{dotenv_file}'
$r_dotenv = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '' -EnvPortProvided $false -DotenvPath '{dotenv_file}'
$r_quoted = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '' -EnvPortProvided $false -DotenvPath '{quoted_dotenv}'
$r_tab = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '' -EnvPortProvided $false -DotenvPath '{tab_dotenv}'
$r_overflow_dotenv = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '' -EnvPortProvided $false -DotenvPath '{overflow_dotenv}'
$r_default = Resolve-StudioPort -CliPort '' -CliPortProvided $false -EnvPort '' -EnvPortProvided $false -DotenvPath '{missing_dotenv}'
$h_v6 = Format-UrlHost -HostValue '::1'
$h_v6b = Format-UrlHost -HostValue '[::1]'
$h_any = Format-UrlHost -HostValue '0.0.0.0'
$lb_ok = (Test-LoopbackHost -HostValue '::1') -and (Test-LoopbackHost -HostValue 'LOCALHOST') -and (-not (Test-LoopbackHost -HostValue '0.0.0.0'))
Write-Output "$r_cli,$r_env,$r_dotenv,$r_quoted,$r_tab,$r_overflow_dotenv,$r_default,$h_v6,$h_v6b,$h_any,$lb_ok"
"""
    proc = subprocess.run(
        [pwsh_exe, "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"PowerShell AST / helper check failed: {proc.stderr}"
    assert proc.stdout.strip() == "9999,8888,9123,9456,9123,8765,8765,[::1],[::1],127.0.0.1,True"
    assert not marker_file.exists(), "Data-only .env parser must never execute shell expressions"

    # End-to-end invocation checks: reject non-loopback without -AllowRemote & reject invalid/overflow -Port
    proc_remote = subprocess.run(
        [pwsh_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(start_ps1), "-HostAddress", "0.0.0.0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_remote.returncode == 1
    assert "-AllowRemote" in (proc_remote.stderr + proc_remote.stdout)

    for bad_port in ("0", "65536", "9999999999999999999999", "abc", ""):
        proc_bad = subprocess.run(
            [pwsh_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(start_ps1), "-Port", bad_port],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc_bad.returncode == 1, f"Expected start.ps1 -Port {bad_port!r} to exit 1"

    bad_env = {**os.environ, "PORT": "9999999999999999999"}
    proc_env_bad = subprocess.run(
        [pwsh_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(start_ps1)],
        env=bad_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_env_bad.returncode == 1
