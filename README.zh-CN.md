# PaperRule

[English](README.md) · [架构说明](docs/architecture.md) · [评测说明](docs/evaluation.md) · [安装与配置](docs/installation.md) · [使用指南](docs/user-guide.zh-CN.md)

**一个跑在本地的多智能体论文改稿工具。** 它能帮你逐行检查论文、先复核再给你看修改对比，还能把导师和审稿人的修改意见存成以后能复用的写作规则。

默认不会擅自改你的原稿，也不会悄悄改你的写作规则——每一步都要你点确认才生效，采纳后随时可以一键撤销。

![PaperRule 工作台：左侧填任务和查看生效规则，中间看逐行修改对比，右侧看具体意见](docs/assets/studio-workbench.png)

*左边设置改稿目标和当前生效的规则，中间直接看逐行对比（红底是原句，绿底是建议改法），右边是对应到具体行号的专家意见。*

## 为什么要做这个，而不是直接把论文丢进对话框？

直接拿一整段论文问通用大模型，通常很快会遇到三个烦人的问题：

1. **顺手改坏原意**：你只想把动机写顺一点，模型改完顺手把公式、引用键或实验数字也动了，还看不出哪句对应哪条意见。
2. **自己写完自己夸**：同一个对话里让模型既当写手又当审稿人，它很容易顺着自己的解释放行；遇到缺实验数据时，甚至会帮你“补”出不存在的结论。
3. **记住的规矩越攒越乱**：导师针对 A 论文引言提的一句要求，下次写 B 论文实验部分时被硬套进来，反而帮倒忙。

PaperRule 的思路很直接：**把“找问题、查材料、动手改、复核结果、记规矩”拆成明确的分工**，而且改动先做成对比补丁放在旁边，你点头采纳才真正写入文稿。

## 一次改稿是怎么跑起来的

提交一段草稿后，系统按顺序调度 5 个各司其职的角色：

1. **主编（Editor）**：先看你的目标，判断要不要查参考资料；等审查完后，再把重复或不该改的意见筛掉。
2. **审稿专家（Reviewer）**：对照你批准过的写作规则和粘贴进来的导师意见，逐行挑出问题。
3. **文献专家（Evidence，按需并行）**：只有你上传了参考材料且任务需要核对依据时才启动，在本地检索相关片段，揪出缺少证据的说法。
4. **写作专家（Writer）**：只改主编选中的那几行，输出逐行对比补丁；如果缺实验数据或条件，直接向你提问，不替你瞎编。
5. **复核专家（Verifier）**：**看不到写作专家写的辩护理由**，只拿原稿和改后稿逐条验收；如果有意见没改到位，就打回重写（最多 1–3 轮）。

![复核退回两轮修改对比视图](docs/assets/studio-rework.png)

*复核发现第 1 轮还有意见没落实，会退回写作专家重改一轮；页面上可以直接点「第 1 轮 / 第 2 轮」对比前后变化。*

## 30 秒跑起来体验

环境只需 **Python 3.12+** 和 **Git**。默认就是**离线示例模式**，不用填 API Key 就能完整体验整套界面和流程：

```bash
git clone https://github.com/Zekun525/paper-rule.git
cd paper-rule
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev,ingest]"

paperrule app --open
```

不想开浏览器，也可以直接在命令行跑一遍离线五专家演示：

```bash
paperrule team-demo --scenario standard --output .tmp-demo
paperrule team-demo --scenario rework --output .tmp-demo-rework
```

**接入你自己的大模型（可选）：** 在终端设置 `PAPERRULE_API_KEY` 和 `PAPERRULE_MODEL`，并在单次任务里勾选同意远程调用即可。更详细的配置（分角色指定不同模型、旧版 `/legacy/` 界面、迁移旧 SQLite 数据）见 [`.env.example`](.env.example) 与 [安装与配置文档](docs/installation.md)。

## 把导师意见变成长期可用的写作规则

导入进来的审稿意见默认只是参考素材，不会偷偷改变你的长期规则。觉得哪条意见值得以后一直遵守时：

1. 导入意见文本，或者直接在审稿意见卡片上点 **「提炼为规则提案」**；
2. 选好适用范围（仅限这篇论文 / 某个章节 / 哪类任务），核对差异和确认哈希；
3. 点 **「批准此版本」** 写入本地 Git 规则库。下次再改这篇论文时，审稿专家会自动加载这条规则。

![规则记忆页面：批准后按作用范围生效](docs/assets/studio-memory.png)

## 背后的 4 个工程设计

如果你打算看代码，这四个取舍最能代表项目的设计思路：

- **轻量 Python 状态机，不套重型框架**（[`src/paperrule/studio/runtime.py`](src/paperrule/studio/runtime.py)）：用大约 325 行 Python 控制路由、并行审查和最多 3 轮返工。每个阶段跑完就存 SQLite，并行阶段如果一边失败，重跑时会自动跳过已经成功的那一边。
- **按角色隔离输入 + 严格结构化输出**（[`context.py`](src/paperrule/studio/context.py)、[`providers.py`](src/paperrule/studio/providers.py)）：专家之间不共享完整聊天记录；复核专家拿不到写作专家的解释理由，避免被“说服”。所有模型调用都走 Responses API 原生 `strict: true` JSON Schema，Python 层还会二次校验行号、原句以及公式、`\cite`/`\ref`、数字有没有被意外改动。
- **本地中英文 BM25 检索，不硬塞向量库**（[`bm25.py`](src/paperrule/retrieval/bm25.py)、[`rules.py`](src/paperrule/studio/rules.py)）：参考资料用本地 Okapi BM25（英文词项 + 中文二元字切分）排序，不用下载 Embedding 模型，也不联网抓文献。长期规则统一保存在 Git 规则库（`MemoryStore`），会话 SQLite 单独放在 `<memory>/cache/studio.sqlite3`，不污染规则的版本历史。
- **把“流程正确性测试”和“大模型文笔评测”拆开**（[`evals/`](evals/team_offline.py)）：确定性测试负责在 CI 里盯住路由、断点续跑、撤销和规则生效；真实模型的写作对比单独放在可选盲评脚本（`evals/team_live.py`）里，**绝不拿离线演示当模型写作质量**。

![内置技术设计展示页 /showcase](docs/assets/studio-design.png)

*点击顶部「技术设计」（或直接访问 `/showcase`），可以在页面里展开查看上述几处对应的真实源码。*

## 目前测了什么（以及没测什么）

- **单元测试与集成测试（`pytest`）**：`607 passed, 1 skipped`（Windows 下 1 条 POSIX 符号链接测试自动跳过）。
- **离线多专家流程测试（`evals/team_offline.py`）**：`13 / 13` 通过（覆盖路由、纯审稿/纯润色短路、并行失败续跑、返工轮次上限、缺数据反问、采纳与撤销、批准规则命中；未调用真实模型）。
- **本机 HTTP 服务联调（`evals/team_http.py`）**：`7 / 7` 通过（真实启动本地服务、未登录拦截、异步运行、文稿版本 `v1 -> v2 -> v3`）。
- **真实大模型盲评对照（`evals/team_live.py`）**：**尚未运行**——需要用户自备 API Key 并显式传入 `--confirm-remote`，针对 [`evals/data/writing_cases.json`](evals/data/writing_cases.json) 里的 6 个中英文合成案例生成盲评表。

完整细节见 [评测说明](docs/evaluation.md)、[架构说明](docs/architecture.md) 与 [测试说明](docs/testing.md)。

## 本地隐私与安全

- 服务只监听本机 `127.0.0.1`，通过启动令牌换取 `HttpOnly` 会话和 CSRF 校验后才能调用接口。
- 你的私人写作规则和论文草稿默认保存在仓库之外的本机目录，不会误提交到 GitHub。
- 远程大模型默认关闭，配置密钥后仍需在单次任务中显式确认才会外发文本。

## 开源协议

[MIT](LICENSE)
