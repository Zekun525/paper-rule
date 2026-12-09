# PaperRule

[English](README.md) · [架构与设计取舍](docs/architecture.md) · [评测说明](docs/evaluation.md) · [安装与启动](docs/installation.md) · [规则操作指南](docs/user-guide.zh-CN.md)

PaperRule 是一个本地优先的多专家科研写作协作台，底层直接连接受哈希审批约束的 Git 规则记忆库（`MemoryStore`）。它将零散的导师/审稿意见拆解为锚定原稿行号的有界修改过程，并允许作者把有价值的意见沉淀为按论文、章节和任务筛选的长期写作规则——全程不静默篡改原稿或长期规则。

![PaperRule 多专家科研写作协作台](docs/assets/studio-workbench.png)

## 解决什么问题

把科研改稿、文献核查、全文润色和长期规则塞进同一段单轮对话时，通常会遇到三类工程问题：

1. **意见与改稿混杂**：模型一次性改写整段后，作者很难定位哪条改写对应哪条意见、触发了哪条规则，也容易在润色时顺手改掉公式、引用或实验数值。
2. **事实与辩护污染复核**：如果写作模型与复核模型共享同一段上下文，复核很容易顺着写作模型的自我解释“放行”，或在缺少数据时帮作者脑补结论。
3. **规则静默漂移**：仅针对某一篇论文某一段的临时抱怨如果不经过作用域约束和人工哈希批准，很快会污染后续其他论文的写作规范。

PaperRule 使用轻量、无额外编排框架依赖的 Python 状态机（[`TeamService`](src/paperrule/studio/runtime.py)）将上述环节拆开，并与单一权威的 Git 规则记忆库（[`MemoryStore`](src/paperrule/persistence/store.py)）直接打通。

## 核心架构与工程取舍

| 模块 | 实现 | 设计决策与取舍 |
| --- | --- | --- |
| **多专家条件编排** | 主编（`route` -> `plan`）、并行审稿 + 按需文献查证（`ThreadPoolExecutor`）、写作 <-> 复核有界返工（`max_rounds` 1..3）（[`runtime.py`](src/paperrule/studio/runtime.py)） | 借鉴 MoE“按需激活专家”思路在应用层做结构化路由（明确**非**参数级 MoE）。宁可多一次轻量路由调用，也让 `polish` 或无材料任务跳过查证、并行阶段支持单边失败后断点续跑。 |
| **角色隔离上下文与结构化输出** | 按角色组装 [`packet()`](src/paperrule/studio/context.py) + Responses API 原生 `strict: true` JSON Schema（[`providers.py`](src/paperrule/studio/providers.py)） | 不透传完整聊天历史，也不依赖多轮 Function Calling。复核专家只看编号原稿、候选稿、选定意见和检索片段，不看写作专家的自我辩护（`rationale`）或审稿讨论。取舍：窄字段可能损失边角背景，因此工作台公开每次调用的精确载荷。 |
| **本地检索与权威规则记忆** | 基于 `build_context` 的 [`select_rules()`](src/paperrule/studio/rules.py) + 本地混合中英文 BM25（[`bm25.py`](src/paperrule/retrieval/bm25.py)） | 规则仅以 `MemoryStore` + `Governance` 为唯一事实源，经过冲突/覆盖解析与 SHA-256 哈希批准；参考材料按行切分为受限片段并用 Okapi BM25（英文词项 + 中文二元字切分）检索——不使用向量库、Embedding 模型或联网抓文献。 |
| **反馈闭环与对照评测** | 采用前原稿不可变、`undo` 恢复历史、公式/引用/数值确定性告警（[`editorial_checks()`](src/paperrule/studio/context.py)）、分层评测（[`evals/`](evals/team_offline.py)） | 未关闭意见触发有限次返工；缺实验数据时直接转交作者提问（`ask_author`）而不编造；把确定性状态机评测与真实大模型盲评严格拆开。 |

![两轮复核退回轨迹与轮次切换](docs/assets/studio-rework.png)

## 快速开始

环境要求：**Python >= 3.12** 与命令行 `git`。默认使用确定性离线示例模式（`real_model_called: false`），无需 API Key 即可完整体验路由、并行、返工、版本回退与规则审批闭环。

```bash
git clone https://github.com/Zekun525/paper-rule.git
cd paper-rule
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev,ingest]"

# 启动本机协作台（默认提供 / 工作台、/showcase 设计说明、/legacy/ 经典规则界面）
paperrule app --open
```

也可以不启动浏览器直接运行离线五专家命令行演示：

```bash
paperrule team-demo --scenario standard --output .tmp-demo
paperrule team-demo --scenario rework --output .tmp-demo-rework
```

### 连接真实大模型（可选）

仅当配置了环境变量、使用 HTTPS 地址（或显式 `PAPERRULE_ALLOW_LOCAL_LLM=1`）且在单次任务中勾选/传入远程同意（`consent_to_remote=true`）时才会发送远程 Responses 请求。环境变量清单见 [`.env.example`](.env.example) 与 [安装说明](docs/installation.md)（支持按角色配置 `PAPERRULE_MODEL_<ROLE>` 及 `PRA_*` 兼容前缀；程序只读取进程环境变量，不自动加载 `.env`）。

### 经典界面保留与旧库迁移

- **经典 React 规则界面**：构建 `frontend/dist`（或随 wheel 打包 `paperrule/web`）后挂载在 `/legacy/`，复用同一套 `HttpOnly` 本地会话与 CSRF 校验。
- **独立库一键迁移**：`paperrule migrate-agent --from /path/to/agent.sqlite3` 将独立 SQLite 中的文稿、运行记录与规则合并导入统一的 `MemoryStore` 与 `<memory>/cache/studio.sqlite3`（实现见 [`migrate.py`](src/paperrule/studio/migrate.py)）。
- **兼容命令**：同时保留 `paperrule serve` 与 `paperrule-agent`（`serve` / `team-demo` / `demo`）。

## 审批门控的长期规则记忆

导入的审稿或导师意见默认仅作为未受信任数据归档，只有作者在“反馈与导入”或审稿意见卡片上点击 **提炼为规则提案**、查看 JSON 差异并明确批准精确的 SHA-256 提案哈希后，规则才会进入当前论文、章节和任务的作用域包：

![哈希批准后的生效规则上下文](docs/assets/studio-memory.png)

## 评测与测试边界

| 检查项 | 命令 | 当前结果 | 验证内容 |
| --- | --- | --- | --- |
| 自动化测试集 | `python -m pytest tests -q` | **607 通过，1 跳过** | 领域模型、哈希审批与回退、作用域过滤、Git 同步隔离、本地鉴权/CSRF、BM25 中英文分词、Responses 结构化契约模拟、SQLite 迁移与 Web API（Windows 下目录符号链接测试 `test_codex_installation.py` 自动跳过） |
| 离线协作状态机评测 | `python evals/team_offline.py --output evals/reports/team-offline.json` | **13 / 13 通过** | 路由、`review`/`polish` 短路、并行失败断点续跑、有界返工（1..3 轮）、缺数据提问、采用/撤销/追问、已批准确定性规则命中（`real_model_called: false`） |
| 回环 HTTP 联调烟测 | `python evals/team_http.py --output .test-tmp/team-http.json` | **7 / 7 通过** | 真实启动 `uvicorn`、未鉴权 `401` 拦截、Session + CSRF 登录、异步多专家运行、不可变版本 `v1 -> v2 -> v3`、代码预览接口 |
| 静态检查与 JS 语法 | `ruff check src tests scripts evals setup.py` 与 `node --check src/paperrule/studio_web/studio.js` | **通过** | Python Lint 与零构建前端脚本语法 |
| Wheel 安装与资产校验 | `python scripts/wheel_smoke.py dist/paperrule-0.3.0-py3-none-any.whl --temporary-root .test-tmp` | **通过** | `studio_web` 与 `paperrule/web`（`/legacy/`）静态资产完整性、`/showcase` 与 Private 目录 `404` 隔离 |
| 隐私与 Git 历史扫描 | `python scripts/privacy_check.py` 与 `python scripts/history_privacy_check.py` | **0 违规** | 全仓库与完整 Git 历史检查，排除密钥、本机绝对路径、个人邮箱及禁止文件 |
| 真实模型盲评对照 | `python evals/team_live.py --confirm-remote --output reports/team-live` | **尚未运行** | 需自行提供真实模型密钥与 `--confirm-remote` 授权，针对 `evals/data/writing_cases.json` 中 6 个中英文合成案例产出随机盲评表与资源统计 |

详见 [`docs/evaluation.md`](docs/evaluation.md)。

![内置技术设计与取舍展示页](docs/assets/studio-design.png)

## 本地安全与隐私边界

- 服务端仅允许绑定 `127.0.0.1`、`localhost` 或 `::1`，通过启动令牌换取 `HttpOnly` 会话 Cookie 与 `X-CSRF-Token` 防跨站调用。
- 私人规则记忆与运行工作区默认存储在仓库外（操作系统用户数据目录或 `--memory` 指定位置），会话数据库保存在 `<memory>/cache/studio.sqlite3` 中，不污染规则 Git 历史。
- 安全边界详情见 [`docs/local-security.md`](docs/local-security.md) 与 [`docs/testing.md`](docs/testing.md)。

## 开源协议

[MIT](LICENSE)
