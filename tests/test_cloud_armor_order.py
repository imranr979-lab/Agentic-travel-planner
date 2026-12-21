"""Cloud Armor evaluates rules in priority order and the first match wins.
A catch-all throttle rule (conform = allow) placed before the WAF rule means the WAF never runs."""
import pathlib
import re

TF = pathlib.Path(__file__).resolve().parent.parent / "infra" / "terraform" / "gcp" / "main.tf"


def test_waf_rule_is_evaluated_before_the_catch_all_throttle():
    text = TF.read_text(encoding="utf-8")
    waf = re.search(r'priority\s*=\s*(\d+)[^\n]*\n\s*match\s*\{\s*expr\s*\{\s*expression\s*=\s*"[^"]*evaluatePreconfiguredWaf', text)
    throttle = re.search(r'action\s*=\s*"throttle"\s*priority\s*=\s*(\d+)', text)
    assert waf and throttle, "could not find the WAF or throttle rule in main.tf"
    assert int(waf.group(1)) < int(throttle.group(1))
