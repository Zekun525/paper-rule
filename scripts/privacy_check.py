"""Scan public candidate files for secrets, private machine paths, personal emails, or internal artifacts."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".test-tmp", ".pytest_cache", ".ruff_cache", "dist", "build"}
FORBIDDEN_FILENAMES = {
    "INTERVIEW.zh-CN.md",
    "RESUME.zh-CN.md",
    "PaperRule_技术展示页.html",
    "交付与使用说明.md",
    ".env",
}
FORBIDDEN_SUFFIXES = {".zip", ".patch", ".sqlite", ".sqlite3", ".db"}

SECRET_PATTERNS = {
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    "private-key": re.compile(r"-----BEGIN (?:OPENSSH|RSA|EC|DSA) PRIVATE KEY-----"),
    "api-key": re.compile(r"(?i)api[_-]?key\s*[:=]\s*['\"]?sk-[A-Za-z0-9]{12,}"),
    "abs-win-home": re.compile(r"(?i)[A-Z]:\\Users\\(?!<|your|example)[A-Za-z0-9._-]+"),
    "abs-posix-home": re.compile(r"/(?:Users|home)/(?!<|your|example)[A-Za-z0-9._-]+/"),
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = (
    "@users.noreply.github.com",
    "@localhost",
    "@example.com",
    "@example.invalid",
    "@test.invalid",
    "@synthetic-attacker.invalid",
)

violations: list[str] = []
for path in ROOT.rglob("*"):
    if any(part in SKIP_DIRS for part in path.parts):
        continue
    if not path.is_file():
        continue
    rel = str(path.relative_to(ROOT))
    if path.name in FORBIDDEN_FILENAMES or path.suffix.lower() in FORBIDDEN_SUFFIXES:
        violations.append(f"{rel} (forbidden artifact/filename)")
        continue
    try:
        content = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        continue
    for label, pattern in SECRET_PATTERNS.items():
        if pattern.search(content):
            violations.append(f"{rel} ({label})")
    for email in EMAIL_RE.findall(content):
        lower = email.lower()
        if not lower.endswith(ALLOWED_EMAIL_DOMAINS):
            violations.append(f"{rel} (non-placeholder email domain: {lower.split('@')[-1]})")

if violations:
    print("Privacy / secret scan blocked:", *sorted(set(violations)), sep="\n")
    sys.exit(1)
print("No secret patterns, absolute home paths, personal emails, or internal artifacts found.")
