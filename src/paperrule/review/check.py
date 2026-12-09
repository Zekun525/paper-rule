from paperrule.domain.models import ReviewFinding, RuleRecord


def extract_avoid_phrase(statement: str, pattern: str = "") -> str:
    """Return the literal phrase from an `avoid: <phrase>` rule pattern or statement."""
    for candidate in (pattern, statement):
        text = (candidate or "").strip()
        if text.casefold().startswith("avoid:"):
            phrase = text[6:].strip()
            if phrase:
                return phrase
    return ""


def check_text(text: str, rules: list[RuleRecord]) -> list[ReviewFinding]:
    findings = []
    lowered = text.casefold()
    for rule in rules:
        if rule.status.value != "active" or rule.check_method != "deterministic":
            continue
        # Deterministic rules use a small explicit marker convention: statement begins "avoid: ".
        if rule.statement.casefold().startswith("avoid: "):
            phrase = extract_avoid_phrase(rule.statement)
            if phrase and phrase.casefold() in lowered:
                findings.append(ReviewFinding(rule_id=rule.id, rule_version=rule.version,
                                              quote=phrase, description=rule.short_title,
                                              evidence=f"Exact phrase found: {phrase}",
                                              recommendation="Review this occurrence against the approved rule.",
                                              severity=rule.severity))
    return findings
