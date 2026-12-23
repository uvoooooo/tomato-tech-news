---
review_status: approved
reviewed_at: 2026-12-23
scope: public
---

<!-- Public context for technical insights. Only already-public information. It ships with the repository and goes to the external model in CI, so never add meeting notes, people, internal plans, unreleased work, or internal question ids. -->

<!-- The pipeline ignores this file until a reviewer sets review_status: approved and fills reviewed_at. Everything below was compiled from public openJiuwen repositories and release notes; check each line against its source before approving. -->

<b>每条洞见要回答一个问题</b>　对照 openJiuwen 已公开的做法，这条新信息能帮助终端 Agent 研发做出什么具体选择？

<b>核心判断</b>　优先选择能说明机制、对照条件和结果的新信息。建议可以借鉴开源模块或论文中的做法，但不推断任何终端产品已经采用或仍然缺少。

| 方向 | 社区已有的公开依据 | 新进展值得推送的条件 |
| --- | --- | --- |
| 记忆写入与检索 | [JiuwenMemory 版本记录](https://github.com/openJiuwen-ai/agent-memory/releases) 公开了分层检索、时间树和文档记忆。 | 在相同上下文预算下找回更多关键证据，或在减少写入量时保持任务完成率。 |
| 多步骤路由 | [X-Router 说明](https://github.com/openJiuwen-ai/model-router/blob/main/python/openjiuwen/x_router/README.md) 公开了按复杂度分档选模和可选的历史反馈。 | 把选错模型后的重试与回退计入成本，比较完成同一任务的总开销。 |

## 01 技术现状｜公开证据

### 1.1 端侧系统级记忆

| 能力 | 公开证据 | 评估新方案时看什么 |
| --- | --- | --- |
| 记忆抽取与写入 | [JiuwenMemory v0.2.0](https://github.com/openJiuwen-ai/agent-memory/releases) 从对话与文本中抽取情景、语义、程序和 core 四类记忆，支持批量写入，并通过音轨转写构建视频记忆。 | 新方法筛掉的写入量，以及是否因此漏掉关键事件。 |
| 混合检索 | v0.2.0 版本记录描述关键词与向量混合召回、L0/L1 分层索引和 RRF 融合，元数据过滤支持 as_of 历史时刻查询。 | 在相同召回预算下比较命中率和时延。 |
| 分层展开与预算 | [JiuwenMemory v0.2.1](https://github.com/openJiuwen-ai/agent-memory/releases) 引入树状分层记忆：父节点作为可检索概要，子节点作为按需展开的证据，展开与 max_tokens 共用预算；首期结构类型为 TIME。 | 相同 Token 预算下，能否找回任务所需的原始证据。 |
| 时序与实体检索 | v0.2.1 版本记录描述 Schema 时序与实体双轴检索，以及文档记忆。 | 信息更新后，新值命中与旧值误用分别如何。 |
| 纠正、遗忘与任务接续 | [JiuwenMemory v0.2.2](https://github.com/openJiuwen-ai/agent-memory/releases/tag/v0.2.2) 提供记忆管理页面（搜索、新增、纠正、遗忘、导出），以及跨会话保存任务目标与进展，供同一 Agent 或获授权的 Agent 接续。 | 换会话后能否接着完成任务，是否重复询问或重复执行。 |
| 经验与技能 | v0.2.2 版本记录描述从执行轨迹提炼经验，并将多条经验归纳为技能草稿。 | 经验复用带来的成功率变化，以及过时经验如何淘汰。 |
| 敏感信息 | v0.2.2 版本记录描述敏感信息识别与按规则脱敏，敏感片段独立加密，并提供 MemoryVault SDK 插件。 | 保护覆盖输入、存储、检索和外发中的哪些环节。 |
| 存储与运行环境 | [agent-memory README](https://github.com/openJiuwen-ai/agent-memory) 列出 SQLite、Redis、PostgreSQL、Milvus、ChromaDB 等后端和 AES-GCM 加密，要求 Python 3.11 及以上。 | 区分本地保存、本地检索和离线推理，端侧可行性需另外核实。 |

### 1.2 智能路由

| 环节 | 公开证据 | 评估新方案时看什么 |
| --- | --- | --- |
| 按复杂度分档 | [X-Router 说明](https://github.com/openJiuwen-ai/model-router/blob/main/python/openjiuwen/x_router/README.md) 用进程内分类器把请求分为 SIMPLE、MEDIUM、COMPLEX、RESEARCH、REASONING 五档，不超过本地能力档位的请求留在本地模型，其余交给对应档位的模型。 | 分类器本身的开销，以及误选后的回退与重试成本。 |
| 历史反馈 | X-Router 的 Bandit 默认关闭。开启后需要宿主为每轮报告质量与成本，只有相似历史足够且差距明显时才改选档位。 | 无反馈、静态路由和反馈路由的对照，并把判分调用计入成本。 |
| 失败降级 | X-Router 说明记录了分类器失败时退回启发式分档，完全不可用时默认 MEDIUM。 | 降级路径对任务成功率和时延的影响。 |

## 03 关键问题库｜公开研究问题

以下问题是公开的通用研究问题，用于匹配新闻，不代表任何产品的内部计划。

| 编号 | 研究问题 | 对照现有能力时看什么 | 优先提取的指标 |
| --- | --- | --- | --- |
| P-MEM-1 | 哪些信息值得长期写入记忆？ | 对比写入前筛选与全部写入，观察节省的写入量和漏掉的关键事件。 | 写入量、关键事件漏记率、任务成功率 |
| P-MEM-2 | 在固定上下文预算下如何召回足够的证据？ | 与按预算展开概要、片段和全文的做法对照。 | 证据覆盖率、任务成功率、检索时延 |
| P-MEM-3 | 信息修改或撤销后，怎样避免旧信息再次生效？ | 与版本化更新和双时间检索对照。 | 新值命中率、旧值误用率 |
| P-ROUTE-1 | 多步骤任务如何兼顾成功率与资源消耗？ | 与固定强模型、静态分档和历史反馈选模对照，计入重试和判分。 | 每个成功任务的总费用、P95 完成时间 |
| P-PRO-1 | 何时应主动提醒用户，何时保持安静？ | 与固定时间提醒对照。 | 漏提醒率、误打扰率 |
| P-DEV-1 | 设备断连或回执丢失后如何安全续办？ | 对比接口回执与设备实际状态，检查是否重复执行。 | 恢复成功率、重复执行率 |
| P-APP-1 | 生成的应用如何支持长期修改？ | 连续修改需求，检查数据、权限和工作流是否保留。 | 数据保留率、回滚成功率 |

## 04 技术约束｜评估外部方案前先核对

- <b>设备资源</b>　记录设备型号、模型规模、内存、功耗、时延和后台运行条件。服务器结果不能直接推算手机表现。
- <b>数据与权限</b>　区分哪些个人数据可采集、可持久化、可跨端同步或可出端。
- <b>任务连续性</b>　关注断网、换端、用户打断和撤销授权后的行为。
- <b>基线与阈值</b>　缺少数据时注明待测，不填推测数值。

## 06 洞见生成与维护规则

<b>日报</b>　有可借鉴技术机制的新闻附一条 50–100 字的技术建议。新闻摘要交代发生了什么，洞见直接说该借鉴、改造或避开什么，以及落在哪个组件上。

<b>生成步骤</b>

1. 核实新闻原文中的机制、实验对象和结果，区分产品演示、公开评测、已发布功能和社区反馈。
2. 从上文找最接近的已有公开做法。解决的是同一个问题时才建议在它基础上扩展；没有可比依据时，指出应加在 Agent 的哪个组件，不下落后或缺失的结论。
3. 先写动作和组件，再写它解决什么问题，有明确代价或适用条件时补一句。不写评测方案，原文没有数据时不写提升幅度。
4. 没有可借鉴的技术机制（如纯产品发布、商业合作），或去掉这条新闻建议照样成立时，不写洞见。

<b>洞见写法示例</b>　以下为研究建议，未做真机验证。

| 新闻涉及的进展 | 可附在摘要后的短洞见 |
| --- | --- |
| P-MEM-2 · 提出新的分层记忆检索方法 | 记忆召回可改为先给概要、命中后再展开证据：在 JiuwenMemory 现有的按预算展开上接入新的分层方式，把 Token 留给任务真正需要的原文，同时保留直接读取全文的退路。 |
| P-ROUTE-1 · 轻量化模型路由算法 | 可借鉴这类轻量分类方法改造 X-Router 的复杂度判断：保持本地优先，分类失败时仍退回启发式分档。分类本身的开销必须低于省下的调用成本，否则不值得替换。 |
