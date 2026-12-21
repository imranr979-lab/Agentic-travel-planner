"""Edge-WAF rule hygiene (lesson from the GCP run: a catch-all rule placed before the WAF rule shadowed it).
Application Gateway evaluates custom rules before the managed OWASP rules, so a custom Allow rule would exempt traffic from XSS/SQLi checks."""
import pathlib
import re

TF = pathlib.Path(__file__).resolve().parent.parent / "infra" / "terraform" / "azure" / "waf.tf"


def test_no_custom_allow_rule_before_managed_rules():
    text = TF.read_text(encoding="utf-8")
    actions = re.findall(r'action\s*=\s*"(\w+)"', text)
    assert actions, "no custom rule actions found in waf.tf"
    assert "Allow" not in actions


def test_managed_owasp_ruleset_is_present():
    assert re.search(r'type\s*=\s*"OWASP"', TF.read_text(encoding="utf-8"))
