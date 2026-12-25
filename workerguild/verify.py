"""确定性验收引擎（Verify Spec 内置规则集）。

v0 只有确定性规则——LLM 裁判按减法清单后置 P2（框架 §13.3）。
规则函数签名: fn(ctx, **params) -> (passed: bool, detail: str)
ctx = {"input": 任务输入 dict, "output_payload": 工人产出的 output 字段（str 或 dict）}

安全原则：未知规则、参数错误一律判不通过（fail-closed）。
"""
import json
import re
from typing import Any, Dict, List, Tuple

from .models import VerifyRule

RuleFnReturn = Tuple[bool, str]


def _text(ctx: Dict[str, Any]) -> str:
    """产出的文本形式（dict 则序列化）。"""
    p = ctx.get("output_payload")
    if isinstance(p, dict):
        return json.dumps(p, ensure_ascii=False)
    return p if isinstance(p, str) else ""


def _md_text(ctx: Dict[str, Any]) -> str:
    """仅当产出是文本时返回，否则空串（文本类规则自动判失败）。"""
    p = ctx.get("output_payload")
    return p if isinstance(p, str) else ""


def r_output_nonempty(ctx) -> RuleFnReturn:
    p = ctx.get("output_payload")
    ok = bool(p) and (not isinstance(p, str) or p.strip())
    return ok, "ok" if ok else "output 为空"


def r_markdown_parsable(ctx) -> RuleFnReturn:
    t = _md_text(ctx)
    if not t.strip():
        return False, "产出不是非空文本"
    if t.count("```") % 2 != 0:
        return False, "代码围栏 ``` 未配对"
    if "\x00" in t:
        return False, "包含非法字符 NUL"
    try:
        from markdown_it import MarkdownIt

        MarkdownIt("commonmark").parse(t)
    except Exception as e:  # pragma: no cover - markdown-it 对常见输入不抛错
        return False, f"解析失败: {e}"
    return True, "ok"


def r_no_trailing_whitespace(ctx) -> RuleFnReturn:
    lines = _md_text(ctx).splitlines()
    bad = [i + 1 for i, ln in enumerate(lines) if ln != ln.rstrip()]
    return (not bad), (f"行尾空白: 第 {bad[:5]} 行" if bad else "ok")


_HEADING_RE = re.compile(r"^(#{1,6})\s", re.M)


def r_heading_hierarchy(ctx) -> RuleFnReturn:
    levels = [len(m.group(1)) for m in _HEADING_RE.finditer(_md_text(ctx))]
    if levels.count(1) > 1:
        return False, "存在多个 H1"
    prev = 0
    for lv in levels:
        if prev and lv > prev + 1:
            return False, f"标题跳级: h{prev} -> h{lv}"
        prev = lv
    return True, "ok"


def r_not_regex(ctx, pattern: str, flags: str = "m") -> RuleFnReturn:
    f = re.M if flags == "m" else 0
    try:
        hits = re.findall(pattern, _md_text(ctx), f)
    except re.error as e:
        return False, f"非法正则: {e}"
    return (not hits), (f"命中 {len(hits)} 处: {hits[:3]}" if hits else "ok")


def r_frontmatter_valid(ctx, required_keys: List[str] = None) -> RuleFnReturn:
    import yaml

    t = _md_text(ctx)
    if not t.startswith("---"):
        return False, "缺少 frontmatter（应以 --- 开头）"
    parts = t.split("---", 2)
    if len(parts) < 3:
        return False, "frontmatter 未闭合"
    try:
        fm = yaml.safe_load(parts[1]) or {}
    except Exception as e:
        return False, f"YAML 解析失败: {e}"
    if not isinstance(fm, dict):
        return False, "frontmatter 不是键值对"
    missing = [k for k in (required_keys or []) if k not in fm]
    return (not missing), (f"缺少字段: {missing}" if missing else "ok")


def r_json_has_keys(ctx, keys: List[str] = None) -> RuleFnReturn:
    p = ctx.get("output_payload")
    if not isinstance(p, dict):
        return False, "output 不是 JSON 对象"
    missing = [k for k in (keys or []) if k not in p]
    return (not missing), (f"缺少字段: {missing}" if missing else "ok")


def r_numbers_positive(ctx, keys: List[str] = None) -> RuleFnReturn:
    p = ctx.get("output_payload")
    if not isinstance(p, dict):
        return False, "output 不是 JSON 对象"
    bad = [k for k in (keys or []) if not (isinstance(p.get(k), (int, float)) and p[k] > 0)]
    return (not bad), (f"非正数或缺失: {bad}" if bad else "ok")


def r_length_ratio(ctx, minimum: float = 0.2, maximum: float = 3.0) -> RuleFnReturn:
    src = json.dumps(ctx.get("input", {}), ensure_ascii=False)
    out = _text(ctx)
    ratio = len(out) / max(1, len(src))
    ok = minimum <= ratio <= maximum
    return ok, (f"ratio={ratio:.2f}" if ok else f"长度比 {ratio:.2f} 不在 [{minimum}, {maximum}]")


def r_contains_all(ctx, terms: List[str] = None, from_input: str = None) -> RuleFnReturn:
    t = _text(ctx)
    src = ctx.get("input", {})
    terms = list(terms or [])
    if from_input:
        cur = src
        for part in from_input.split("."):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        if isinstance(cur, list):
            terms += [str(x) for x in cur]
    missing = [x for x in terms if str(x) not in t]
    return (not missing), (f"缺失术语: {missing[:5]}" if missing else "ok")


def r_line_count_range(ctx, min_lines: int = 0, max_lines: int = None) -> RuleFnReturn:
    p = ctx.get("output_payload")
    if not isinstance(p, str):
        return False, "产出不是文本"
    n = len(p.splitlines())
    ok = n >= min_lines and (max_lines is None or n <= max_lines)
    return ok, ("ok" if ok else f"行数 {n} 不在 [{min_lines}, {'∞' if max_lines is None else max_lines}]")


BUILTIN = {
    "output_nonempty": r_output_nonempty,
    "markdown_parsable": r_markdown_parsable,
    "no_trailing_whitespace": r_no_trailing_whitespace,
    "heading_hierarchy": r_heading_hierarchy,
    "not_regex": r_not_regex,
    "frontmatter_valid": r_frontmatter_valid,
    "json_has_keys": r_json_has_keys,
    "numbers_positive": r_numbers_positive,
    "length_ratio": r_length_ratio,
    "contains_all": r_contains_all,
    "line_count_range": r_line_count_range,
}


class VerifyEngine:
    def run(self, rules: List[VerifyRule], ctx: Dict[str, Any]) -> Dict[str, Any]:
        results = []
        for rule in rules:
            fn = BUILTIN.get(rule.id)
            if fn is None:
                results.append({"id": rule.id, "passed": False, "detail": "未知规则（fail-closed 判不通过）"})
                continue
            try:
                passed, detail = fn(ctx, **rule.params)
            except TypeError as e:
                passed, detail = False, f"规则参数错误: {e}"
            results.append({"id": rule.id, "passed": bool(passed), "detail": detail})
        return {"passed": all(x["passed"] for x in results), "results": results}
