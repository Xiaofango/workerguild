from workerguild.models import VerifyRule
from workerguild.verify import VerifyEngine


def run(rules, inp, out):
    return VerifyEngine().run(rules, {"input": inp, "output_payload": out})


def test_output_nonempty():
    assert run([VerifyRule("output_nonempty")], {}, "x")["passed"]
    assert not run([VerifyRule("output_nonempty")], {}, "   ")["passed"]
    assert not run([VerifyRule("output_nonempty")], {}, None)["passed"]


def test_trailing_whitespace():
    assert not run([VerifyRule("no_trailing_whitespace")], {}, "abc  \nok")["passed"]
    assert run([VerifyRule("no_trailing_whitespace")], {}, "abc\nok")["passed"]


def test_bullets_normalized():
    rule = [VerifyRule("not_regex", {"pattern": "^[ \t]*[*+] "})]
    assert run(rule, {}, "- a\n  - b")["passed"]
    assert not run(rule, {}, "* a")["passed"]
    assert not run(rule, {}, "  + a")["passed"]
    
    
    def test_regex_match():
        rule = [VerifyRule("regex_match", {"pattern": "^-- Best regards$"})]
        assert run(rule, {}, "Hello\n\n-- Best regards")["passed"]
        assert run([VerifyRule("regex_match", {"pattern": "three"})], {}, "one two three")["passed"]
        result = run(rule, {}, "Hello\n\n-- Regards")
        assert not result["passed"]
        assert "-- Best regards" in result["results"][0]["detail"]
    

def test_regex_match_invalid_regex_fails_closed():
    result = run([VerifyRule("regex_match", {"pattern": "([invalid"})], {}, "any output")
    assert not result["passed"]
    assert result["results"][0]["detail"]
    

def test_regex_match_non_text_output():
    assert not run([VerifyRule("regex_match", {"pattern": "x"})], {}, {"words": 3})["passed"]
    
    
    def test_markdown_parsable():
    assert not run([VerifyRule("markdown_parsable")], {}, "```py\nunclosed")["passed"]
    assert run([VerifyRule("markdown_parsable")], {}, "# hi\n\ntext")["passed"]
    assert not run([VerifyRule("markdown_parsable")], {}, {"words": 3})["passed"]


def test_heading_hierarchy():
    assert not run([VerifyRule("heading_hierarchy")], {}, "# a\n\n### b")["passed"]  # 跳级
    assert not run([VerifyRule("heading_hierarchy")], {}, "# a\n\n# b")["passed"]  # 多个 H1
    assert run([VerifyRule("heading_hierarchy")], {}, "# a\n\n## b\n\n### c")["passed"]


def test_frontmatter_valid():
    rule = lambda keys: [VerifyRule("frontmatter_valid", {"required_keys": keys})]
    good = "---\ntitle: t\ndate: 2026-01-01\n---\n\nbody"
    assert run(rule(["title", "date"]), {}, good)["passed"]
    assert not run(rule(["lang"]), {}, good)["passed"]
    assert not run(rule(["title"]), {}, "no frontmatter")["passed"]
    assert not run(rule(["title"]), {}, "---\ntitle: [unclosed\n---\n")["passed"]


def test_json_rules():
    ok = {"words": 3, "chars": 10, "reading_minutes": 1}
    rules = [VerifyRule("json_has_keys", {"keys": ["words", "reading_minutes"]}),
             VerifyRule("numbers_positive", {"keys": ["words", "reading_minutes"]})]
    assert run(rules, {}, ok)["passed"]
    assert not run(rules, {}, {"words": 0, "reading_minutes": 1})["passed"]
    assert not run(rules, {}, "not a dict")["passed"]


def test_length_ratio():
    rule = [VerifyRule("length_ratio", {"minimum": 0.2, "maximum": 4.0})]
    assert run(rule, {"content": "x" * 100}, "y" * 100)["passed"]
    assert not run(rule, {"content": "x" * 100}, "y" * 1000)["passed"]


def test_unknown_rule_fails_closed():
    rep = run([VerifyRule("no_such_rule")], {}, "whatever")
    assert not rep["passed"]
    assert "未知规则" in rep["results"][0]["detail"]
