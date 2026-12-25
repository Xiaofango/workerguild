# Verify Spec（验收标准 DSL）v0

验收是整个商业模式的风险闸门。v0 只做**确定性规则**——机器可判、零成本、可复现；LLM 裁判按减法清单后置 P2。

## 规则文件

```yaml
rules:
  - id: markdown_parsable
  - id: no_trailing_whitespace
  - id: not_regex
    pattern: '^[ \t]*[*+] '
```

## 内置规则集

| 规则 id | 参数 | 判定 |
|---|---|---|
| `output_nonempty` | — | 产出非空 |
| `markdown_parsable` | — | 围栏配对、无非法字符、markdown-it 解析通过 |
| `no_trailing_whitespace` | — | 无行尾空白 |
| `heading_hierarchy` | — | 标题不跳级（h1→h3 违规）、至多一个 h1 |
| `not_regex` | `pattern` | 正则不命中产出（用于「列表符号已统一」等） |
| `frontmatter_valid` | `required_keys` | frontmatter 存在、YAML 合法、必填字段齐全 |
| `json_has_keys` | `keys` | 结构化产出含必填字段 |
| `numbers_positive` | `keys` | 指定数值字段为正 |
| `length_ratio` | `minimum`,`maximum` | 产出长度 / 输入长度在区间内（防翻译丢内容） |
| `contains_all` | `terms` 或 `from_input` | 指定术语全部出现 |
| `line_count_range` | `min_lines`,`max_lines`（均可选） | 文本产出行数在区间内（含边界）；非文本判不通过 |

## 评估语义

- **全部规则通过才算通过**（AND）；
- **未知规则判不通过**（fail-closed）：新规则在旧引擎上不会静默放行；
- 规则出错（参数不匹配等）判不通过并给出原因。

## 评估上下文

规则可引用任务输入（`input`）与工人产出（`output_payload`），例如 `length_ratio` 拿输入长度做分母。

**产出约定**：文本类工人把产物包在 `output.content`（字符串），引擎解包后按文本判定；
结构化工人直接输出对象（不得使用顶层字符串字段 `content`），引擎按 JSON 对象判定。

## 已知限制（v0）

- 标题类规则不区分代码块内的 `#`（误报可能）；
- 无任务级覆盖、无裁判 rubric——均已在路线图。

## 扩展路径

- P1：任务级验收覆盖、自定义规则注册表；
- P2：`judge` 段（裁判模型 rubric），仅在确定性验收失败 / 抽样时触发（控制成本，见框架 §14）。
