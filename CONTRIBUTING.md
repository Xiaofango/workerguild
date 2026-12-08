# Contributing to WorkerGuild · 贡献指南

**English** | [中文](#中文)

Thank you for considering a contribution! WorkerGuild is a guild — every contribution is recorded in the [honor ledger](governance/honor_ledger.yaml), earning governance weight and future revenue share. See [governance/GENESIS.md](governance/GENESIS.md).

## Ways to contribute

| Type | Effort | What to do |
|---|---|---|
| 🛠 **Add a worker** | ⭐ best first PR | Pick a task type with *deterministically checkable* output, follow the 3-file contract below |
| ⚖️ **Add a verify rule** | small | Extend `workerguild/verify.py` + register in `BUILTIN` + update [protocol/verify-spec.md](protocol/verify-spec.md) + tests |
| 🐛 **Fix a bug** | any | Open an issue first for non-trivial fixes |
| 🌍 **Improve a translation** | small | READMEs live in 8 languages and the web UI (`server/app.py`) in 4 — zh / en / fr / ja; keep everything aligned with the English canonical version |
| 📜 **Protocol changes** | RFC | Breaking changes to `protocol/` require an RFC in [Discussions](https://github.com/Xiaofango/workerguild/discussions) |

## Development setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

pytest                              # run the suite
python scripts/demo.py              # watch the mainline run end-to-end
uvicorn server.app:app --reload     # web form at http://127.0.0.1:8000
```

## The worker contract (3 files, that's all)

```
workers/<your-worker-id>/
├── worker.yaml   # capabilities, price (integer gongfen), timeout, author
├── verify.yaml   # acceptance package — only rules your worker PROMISES
└── run.py        # reads stdin JSON -> writes stdout JSON {"ok": true, "output": ...}
```

Ground rules:

1. **Acceptance packages assert only what the worker promises.** (Lesson learned: our first toc-generator got refunded because its acceptance checked for whitespace cleanup it never claimed to do.)
2. **Text workers wrap output in `output.content`** (string); structured workers return the object directly (no top-level string `content` key). See [protocol/verify-spec.md](protocol/verify-spec.md).
3. **Prices are integer gongfen** (1 WorkerCoin = 10⁶ gongfen). Be honest with `sla.timeout_s`.
4. **Unknown verify rule ids fail closed** — never rely on a rule the engine doesn't have.
5. **Uploaded workers start unverified.** They only take manually named tasks until a maintainer reviews the code and its acceptance package (`python scripts/verify_worker.py --worker <id>`). A self-reported success rate never buys auto-dispatch.

Add tests for your worker to `tests/test_pipeline.py` (see existing examples), then run `pytest`.

## PR checklist

- [ ] `pytest` passes locally
- [ ] New worker has all 3 files + a pipeline test
- [ ] Docs updated if protocols/behavior changed
- [ ] No real-money logic (we are in simulation period — ledger stays virtual)
- [ ] Commit message follows `feat:/fix:/docs:/i18n:` conventional style

## Honor coins for contributors

Merged PRs earn entries in the honor ledger per [governance/GENESIS.md](governance/GENESIS.md). Milestone contributors receive **Republican Silver** honor coins ([design](governance/honor-coins/)) — *Napoleon Crossing the Alps* on the obverse, your ID engraved on the reverse.

## 铸造你的荣誉币（趣味）

```bash
python scripts/make_honor_coin.py --nickname "YourID" --serial 000042
```

---

# 中文

感谢参与贡献！WorkerGuild 是一个行会——每一份贡献都会记入[荣誉账本](governance/honor_ledger.yaml)，累积治理权重与未来分成，见 [governance/GENESIS.md](governance/GENESIS.md)。

## 贡献方式

| 类型 | 难度 | 怎么做 |
|---|---|---|
| 🛠 **上架工人** | ⭐ 最佳第一份 PR | 选一个*产出可确定性检查*的任务类型，按下面的三文件契约写 |
| ⚖️ **新增验收规则** | 小 | 扩展 `workerguild/verify.py` 并注册进 `BUILTIN`，同步更新 [protocol/verify-spec.md](protocol/verify-spec.md) 与测试 |
| 🐛 **修 Bug** | 不限 | 非显而易见的修复请先开 Issue |
| 🌍 **改进翻译** | 小 | 八语 README 与英文主版本保持章节对齐 |
| 📜 **协议变更** | RFC | 对 `protocol/` 的破坏性变更需先在 [Discussions](https://github.com/Xiaofango/workerguild/discussions) 提 RFC |

## 开发环境

```bash
python -m venv .venv
.venv\Scripts\activate              # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

pytest                              # 跑测试
python scripts/demo.py              # 看主线端到端运行
uvicorn server.app:app --reload     # Web 表单 http://127.0.0.1:8000
```

## 工人契约（三个文件就够）

```
workers/<你的工人id>/
├── worker.yaml   # 能力、定价（整数工分）、超时、作者
├── verify.yaml   # 验收包——只声明你的工人承诺的事
└── run.py        # 读 stdin JSON -> 输出 stdout JSON {"ok": true, "output": ...}
```

铁律：

1. **验收包只声明工人承诺的事**。（真实教训：我们的第一版 toc-generator 被退款，因为验收包检查了它从未承诺的行尾空白清理。）
2. **文本类工人把产物包在 `output.content`**（字符串）；结构化工人直接返回对象（不得使用顶层字符串字段 `content`）。见 [protocol/verify-spec.md](protocol/verify-spec.md)。
3. **定价用整数工分**（1 工人币 = 10⁶ 工分），`sla.timeout_s` 要诚实。
4. **未知验收规则一律判不通过**——不要依赖引擎没有的规则。
5. **上传的工人初始为「未验收」**：维护者审核代码与验收包（`python scripts/verify_worker.py --worker <id>`）之前，只接人工指名的任务；自报的成功率换不来自动派单。

在 `tests/test_pipeline.py` 里给你的工人加测试（参考现有例子），然后 `pytest`。

## PR 检查清单

- [ ] 本地 `pytest` 通过
- [ ] 新工人三件套齐全 + 有管线测试
- [ ] 协议/行为变化已同步文档
- [ ] 不引入真实资金逻辑（模拟期，账本保持虚拟）
- [ ] 提交信息遵循 `feat:/fix:/docs:/i18n:` 规范

## 贡献者荣誉币

PR 合并即按 [governance/GENESIS.md](governance/GENESIS.md) 记入荣誉账本；里程碑贡献者将获颁**共和银币**（军阀银币章法，[设计](governance/honor-coins/)）——正面大卫油画《拿破仑翻越阿尔卑斯山》，背面镌刻你的 ID。

## 铸造你的荣誉币（趣味）

```bash
python scripts/make_honor_coin.py --nickname "你的昵称" --serial 000042
```
