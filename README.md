# Alta Lex 全球诉讼与仲裁（Global Litigation & Arbitration）产品设计、状态流转与 PRD 对照审阅

- **审阅用途**：供团队直接审阅当前 Litigation 的产品定位、完整运行逻辑、提示词原文与核心实现代码。本仓库为独立审阅仓，不直接改动公司代码库，不含任何密钥或环境配置。
- **代码快照来源**：本地开发分支 `feat/litigation-autonomous-agent-1218`，提交 `4cea1120e`（已完成共享层反侵入清理、三层纯英文诉讼提示词重构，以及上一轮真模型实测暴露的 6 处后端根因修复；尚未推送至公司仓，也尚未部署至测试站）。
- **核对基准**：66 页原始《全球争议解决 Agent PRD v5.0》第 1 至 13 章、原始独立《Routing》分流规范。

---

## 一、产品定位与核心提分机制（一页看懂）

Litigation 在**面向律师的业务定位上是独立产品**（拥有独立的入口分流、独立的四套英文诉讼专业大脑、独立的案件台账和 4/5 区保密防线），在**底层工程上嵌在 Alta Lex 同一套平台里**（复用账号、项目、文件、Word 和模型引擎，按需调用公司已有的 `Tabular Review`、`Global Research`、`Knowledge Base` 与 `Sandbox`）。

很多同事会问：**既然公司标准版底层也是同一个大模型，Litigation 到底靠什么在真正复杂的诉讼和仲裁里拉开差距？** 回到 PRD 原文，核心不是把流程写死，而是下面四套机制配合工作：

```mermaid
flowchart TD
    Case["复杂多轮诉讼或仲裁案件 (50+ 附件 / 陌生法域 / 多轮翻盘)"] --> M1["1. 动态升档与降档 (PRD 4.1 / 4.2)"]
    Case --> M2["2. 子 Agent 专项搜索与角色隔离 (PRD 4.5 / 5.1 / 9)"]
    Case --> M3["3. 跨轮结构化台账与局部重规划 (PRD 4.2 / 4.3 / 7 / 8)"]
    Case --> M4["4. 执业合规与防泄密硬闸门 (PRD 4.4 / 10.6-10.8 / 11.2-11.3)"]

    M1 --> R1["简单案走快速通道跳过重流程; 局部争议解完立刻降回轻流程; 重大冲突才升档展开完整规划"]
    M2 --> R2["研究子助手受双日期、当地语言官方原文、脱敏提问和独立盲查约束; 起草与审阅隔离在密封包里互相挑刺"]
    M3 --> R3["靠 Tabular Review 拉齐跨文件事实并写入台账; 新补件进来只重做受影响部分, 保留仍成立的核算与结论"]
    M4 --> R4["4/5区保密文件检索前先排除; 管辖未定前硬拦实体答辩; 局部改稿逐字锁死律师保留段; 禁止代写证人宣誓书"]
```

---

## 二、当前方案完整运行 State Chart（案件从进入到交付怎么流转）

```mermaid
stateDiagram-v2
    [*] --> S1_Entry

    state "S1 入口分流与非诉隔离" as S1_Entry
    state "S1B 公司标准非诉助手" as S1B_Std
    state "S2 读原件与复杂度分档" as S2_Triage
    state "S3 案卷基准日与最紧时效核查" as S3_Limitation
    state "S4 三方向自主规划与按需调公司工具" as S4_PlanTools
    state "S5 冲突处理、律师确认与局部重规划" as S5_Replan
    state "S6 隔离环境起草或局部改稿" as S6_Draft
    state "S7 独立只读审阅与比例对抗复核" as S7_Review
    state "S8 结案交付与对外放行闸门" as S8_Release

    S1_Entry --> S1B_Std: 纯非诉项目或混合项目下午非诉会话
    S1B_Std --> S2_Triage: 附件检出法院传票或仲裁通知且用户确认升级
    S1B_Std --> [*]: 原生完成非诉任务 (0个诉讼工具)

    S1_Entry --> S2_Triage: 确认为诉讼或仲裁委托

    S2_Triage --> S3_Limitation: 读清案卷并产出 taskRoutes (FAST / STANDARD / COMPLEX)

    S3_Limitation --> S4_PlanTools: 锚定案卷委托日 as_of, 算出最早到期日

    S4_PlanTools --> S5_Replan: 发现管辖冲突、条款矛盾、金额分歧或新补件
    S4_PlanTools --> S6_Draft: 简单案直出或复杂案完成必要查证与规则档案

    S5_Replan --> S4_PlanTools: 升档或降档, 仅重开受影响任务并保留有效成果
    S5_Replan --> S6_Draft: 收到律师决定或先按已授权内部草稿推进

    S6_Draft --> S7_Review: 锁定任务书并产出文稿或局部改稿

    S7_Review --> S6_Draft: 检出漏答段落、保留段改动、期限或引文错误则返修
    S7_Review --> S8_Release: 独立复核通过或输出诚实 PARTIAL_REVIEW

    S8_Release --> [*]: 内部工作稿直接交付; 对外提交须律师签核放行
```

---

## 三、PRD 四大支柱与当前进度总览图

```mermaid
flowchart LR
    subgraph PRD["66页原始 PRD 四大支柱"]
        P1["支柱1: 架构隔离与安全红线 (PRD 5 / 11)"]
        P2["支柱2: 自主规划与全球法域 (PRD 2 / 3 / 4 / 6 / 10)"]
        P3["支柱3: 按需调用公司能力 (PRD 7 / 8 / 9)"]
        P4["支柱4: 公开高难基准与上线验收 (PRD 12 / 13)"]
    end

    subgraph STATUS["当前快照 4cea1120e 实际位置"]
        S1["本地已完成约 85%-90%: 双状态隔离、12个共享文件净删约1180行、litigationGate动态挂载、4/5区防线全封堵; 剩测试站联调与2个大文件深拆"]
        S2["代码与提示词完成约 80%, 真模型待重跑: 三层纯英文诉讼提示词与6处后端根因刚合入, 尚未用新版重跑高难公开题"]
        S3["部分真跑通: HK已实通Vertex表格审阅与沙盒; 知识库缺线上三引擎语义召回实测; 联网查法2x2对照未做"]
        S4["核心缺口: GLB仅跑过闭卷GLBTZ(53/78)且新版未跑VANTRA; LegalReasonBench未跑原版全套; 缺当地律师双盲验收"]
    end

    P1 --> S1
    P2 --> S2
    P3 --> S3
    P4 --> S4
```

---

## 四、逐环节对照表：PRD 应该达到的效果 vs 现在达到的效果 vs 提示词与代码直达

> 表格内所有链接均为本仓库相对链接，点击即可直接查看完整提示词原文或源码精确行号。
> 状态标记：`[已验证]` 本地代码与真模型或回归已验证；`[代码已改待重跑]` 刚合入最新快照，待下一步真模型实测；`[未完成]` 明确存在缺口。

| 状态与对应 PRD 章节 | 完整设计应该达到的效果（PRD 原文要求） | 当前实际达到的效果（提交 `4cea1120e`） | 点击直达提示词 / 代码 |
|---|---|---|---|
| **S1 入口分流与共享层反侵入**<br/>PRD §5.1, §11.2–11.3 | 1. 普通非诉与混合项目下午新开的非诉会话完全不受诉讼规则干扰。<br/>2. 项目内存在诉讼台账时，跨会话静默守住 4/5 区保密文件和诉讼保全红线。<br/>3. 通用平台底座不写死诉讼流程、单国法条或脆弱提示词切片。 | `[已验证]` 完成“本轮是不是诉讼”与“项目有无保密台账”双状态拆离：42 条非诉反例 0 误拉，纯非诉 `REDLINE` 合同修订调用诉讼工具 0 次。拆除 3 处脆弱提示词切片与原生 SQL，移出共享 `tools/` 里的香港/内地单法域文件，12 个共享文件净删约 1,180 行侵入代码，Worker 的 `litigationGate` 改为仅诉讼会话动态挂载，并配 11 条永久边界测试。<br/>**剩余缺口**：共享大文件 `research_pro.py`、`bridge.py` 深度拆离留待下一阶段。 | 入口与分流：[litigation_entry.py](code/backend/litigation_entry.py#L329)<br/>Worker 隔离：[litigation-profile.ts](code/worker/litigation-profile.ts#L48-L81)、[tool-extensions.ts](code/worker/tool-extensions.ts#L44-L109)<br/>共享薄钩子：[hooks.py](code/backend/litigation_ext/hooks.py#L431-L519)、[skill_sections.py](code/backend/litigation_ext/skill_sections.py)<br/>边界测试：[test_shared_architecture_boundary.py](code/tests/test_shared_architecture_boundary.py) |
| **S2 读原件与复杂度分档（升档 / 降档）**<br/>PRD §4.1 + Routing | 1. 先读原件，按争议耦合度而非文件数或标的额决定走 `SIMPLE_FAST` 还是 `COMPLEX_DYNAMIC`。<br/>2. 简单案跳过重计划、攻防和重复确认；单点争议解决后可降回轻流程；重大管辖/程序冲突自动升档。 | `[已验证]` 极简短案 `Y02` 提速 **8.16 倍**（617.6s 降到 75.7s）；`CN` 次轮补入仲裁协议后自动升档 `COMPLEX_DYNAMIC`。本版统一了 `routing.py` 与 `intake` 的 `hold_for_jurisdiction` 单一判断源并新增结构化 `preliminary_notice` 字段，消除此前香港案 4 次白跑。 | 主控提示词：[litigation-main.md](prompts/litigation-main.md#L28-L32)<br/>分档引擎：[routing.py](code/domain/routing.py#L215-L455)<br/>回归测试：[test_runtime_root_causes.py](code/tests/test_runtime_root_causes.py) |
| **S3 案卷基准日与最紧时效优先**<br/>PRD §4.1, §6.7 | 1. 建案立即核查每项请求、反请求的时效，不拖到实体分析之后。<br/>2. 严格以案卷委托日 `as_of` 为基准，绝不用运行机器当天日期误判过期。<br/>3. 急件首段先写最早候选到期日、最迟启动日和立即保权动作，不因未核实谈判或延长理由推后提醒。 | `[代码已改待重跑]` 上一版坦桑尼亚案因拿机器 12 月日期把 10 月委托里的 60 天期限误判过期，丢了 6 项。本版已把 `as_of` 与最紧期限迁入常驻核心提示词，后端状态与闸门回执新增 `limitationCheckPending` 台账提醒，并清理 `urgent.py` 仅香港 4 条法条硬编码。<br/>**待验证**：需立刻重跑坦桑尼亚原题验证提分。 | 执业规范：[craft-rules.md](prompts/craft-rules.md#L5-L10)<br/>主控时效核心：[litigation-main.md](prompts/litigation-main.md#L9-L13)<br/>通用加急期限：[urgent.py](code/domain/urgent.py#L118-L245) |
| **S4A 陌生法域规则档案与三方向自主规划**<br/>PRD §2.2, §2.3, §4.2 | 1. 不靠国家名单工作，按 7 步法为陌生法域临时建 9 类有来源的规则档案。<br/>2. 首次引用法规必须写官方全称并附精确条段；判例后查后续修法；一国多法域（如大陆与桑给巴尔）直接回答资产能否触达。<br/>3. 按“目标倒推、事件推进、主动查漏”三方向动态规划。 | `[代码已改待重跑]` 本版改用**三层纯英文诉讼提示词**（不动公司非诉原版一字），补全 7 步法、9 类规则档案、临时保全与固有管辖权、法规全称与多法域直答。<br/>**待验证**：上一版闭卷坦桑尼亚得 53/78（落后公司标准版 59/78），新版提示词尚未重跑，开网陌生法域也尚未实测。 | 执业规范：[craft-rules.md](prompts/craft-rules.md#L11-L22)<br/>主控规划与法域：[litigation-main.md](prompts/litigation-main.md#L14-L32)<br/>提示词三层装配：[worker_agents_prompt_wiring.ts](code/excerpts/worker_agents_prompt_wiring.ts)<br/>规划引擎：[planning.py](code/domain/planning.py) |
| **S4B 公司共享能力按需调用**<br/>PRD §7.2, §9 | 1. 跨多份文件批量提取用 `Tabular Review`，金额期限精算用 `Sandbox`，律所模板用 `Knowledge Base`，当地法与判例用 `Global Research`（带双日期、当地语言原文、脱敏提问、独立盲查与四级来源状态）。<br/>2. 表格无结果时不能静默丢事实。 | `[代码已改待重跑]` `HK` 已真实跑通公司 Vertex `Tabular Review`（`status=verified`）与 `Sandbox`；本版修掉了表格搜不到片段假标 `completed`（改为回退读已编译块或报 `TABULAR_NO_SOURCE_BLOCKS` 并提示改用 `file_read`）与工作簿拒 `=DATE()` 算式的问题；研究提示词补齐 PRD 第 9 章全部纪律。<br/>**缺口**：开放联网 2×2 查法对照与真实律所知识库语义召回未实测。 | 研究提示词：[litigation-research.md](prompts/litigation-research.md)<br/>按需技能卡：[SKILL.md](prompts/SKILL.md)<br/>表格兜底：[tabular_empty_block_fallback.py](code/excerpts/tabular_empty_block_fallback.py)<br/>算式白名单：[litigation_workbook.py](code/backend/litigation_workbook.py)<br/>知识库预过滤：[kb_prefilter_whitelist.py](code/excerpts/kb_prefilter_whitelist.py)<br/>官方源搜索扩展：[official_search.py](code/backend/litigation_ext/official_search.py) |
| **S5 冲突处理、局部重规划与律师确认**<br/>PRD §4.2–4.4, §4.6 | 1. 新材料或新规则进来时，只重开受影响任务，保留未受影响的有效工作，不推倒重来。<br/>2. 区分“某人说了什么 / 证据证明什么 / 文书采用什么”，仅就真正待决事项发律师确认卡，支持有条件答复。 | `[已验证]` 宁澜两轮最小变动实测做到 0 漏改、0 误改（仅甲单停稿、乙单与对账保留）。本版进一步修掉确认卡按文本微调报错（改按 `card_id` / `interaction_id` 精确匹配）、同批校验保留全部报错序号，以及中文概述词被当造假数字误杀的问题。 | 确认卡匹配：[decisions.py](code/backend/decisions.py)<br/>事实数字核查：[fact_check.py](code/domain/fact_check.py) |
| **S6 隔离环境起草与局部改稿**<br/>PRD §10.3, §10.5, §10.8 | 1. 在隔离环境仅按锁定任务书与获准材料起草，看不到内部策略和 4/5 区机密。<br/>2. 答辩前对照对方全文核查是否存在漏映射段落，未进入实体阶段者标 `DEFERRED_TO_PLEADING`。<br/>3. 局部改稿确认文书状态，锁定段 `PRESERVE` 逐字不动，修订段 `REVISE` 禁占位符，并全文连带扫描定义、金额和交叉引用。 | `[已验证]` `HK` 两轮均交出完整独立英文 Answer 拿 100/100 满分；`FNC2` 局部改稿 96.5 分反超裸模型 92.5 分且零占位符。本版在起草提示词补全 PRD §10.3 第 3 步未映射原文核查、`DEFERRED_TO_PLEADING` 与 §10.8 全文连带扫描，并保留防回溯正则与占位符硬拦截。 | 起草提示词：[litigation-drafting.md](prompts/litigation-drafting.md)<br/>初步答复判断：[arbitration_answer.py](code/domain/arbitration_answer.py)<br/>保留段与反占位：[placeholders.py](code/domain/placeholders.py) |
| **S7 独立只读审阅与比例对抗复核**<br/>PRD §4.5, §5.1, §10.9 | 1. 独立只读审阅不看起草思路、不改文件；看不全材料必须诚实返回 `PARTIAL_REVIEW`。<br/>2. 拆解裁判文书须区分 6 类 `utterance_role`，不能把当事人陈述或附带意见当成约束性认定。<br/>3. 按案件轻重决定快速防御检查、单点挑战或隔离三角色攻防，分开“当前可得”与“以后可能取得”视角。 | `[代码已改待重跑]` `HK` 与 `GLBTZ` 已自动派发独立只读审阅；本版在审阅提示词补齐 6 类 `utterance_role`、漏映射、案卷基准日 `as_of`、法规全称与多法域直答检查。<br/>**缺口**：在 55 附件或多轮硬题上，隔离三角色攻防到底带来多少实测提分，还缺系统对照证据。 | 审阅提示词：[litigation-review.md](prompts/litigation-review.md)<br/>对抗引擎：[adversarial.py](code/domain/adversarial.py) |
| **S8 结案交付、保密放行与跨境合规**<br/>PRD §10.6, §11.2–11.4 | 1. 内部草稿可交付但不冒充可提交定稿；对外提交和导出须过放行闸门、律师签核与整份文件元数据扫描。<br/>2. 跨法域数据出境提示不得写死单一法域。<br/>3. 完整长答卷不得误报异常结案。 | `[代码已改待重跑]` 12 条安全绕过全封堵，跨境合规改为全球多法域规则表；本版抽离 `delivery-hooks.ts` 并根治此前 `HK` / `GLBTZ` 完整长答卷被误标 `settled_warning` 的问题。<br/>**缺口**：测试站网页端真实登录、权限、SuperDoc 协作和扣费尚未联调。 | Worker 交付扩展：[delivery-hooks.ts](code/worker/delivery-hooks.ts)<br/>放行与权限：[release.py](code/domain/release.py)<br/>全球跨境规则：[cross_border.py](code/domain/cross_border.py) |

---

## 五、关于“知识库真实召回”在代码侧到底能检查什么？

针对知识库召回，把能在本机代码侧测的与必须上测试站测的彻底拆成三层（详见 [kb_prefilter_whitelist.py](code/excerpts/kb_prefilter_whitelist.py)）：

| 检查层次 | 本机代码侧能不能做 | 当前状态与说明 |
|---|---|---|
| **第 1 层：检索前白名单过滤与防泄密逻辑** | **能，已做完** | 代码先算出项目下允许读取的正向 `allowed_file_ids`，先排除 4/5 区受限文件再查，结果回来再逐条过 `_verify_whitelist_items` 复核；若底层适配器不支持 `exclude_file_ids`，直接报错中止（`LIT_PREFILTER_UNSUPPORTED`），绝不先查再让模型忽略。 |
| **第 2 层：端到端知识库导入与 MySQL 词法兜底真实召回** | **能，代码侧可立刻补跑** | 当本机没连 OpenSearch/Qdrant/Neo4j 时，`bridge.py` 会走 `retrieve_knowledge_blocks_fallback` 查本地 MySQL `knowledge_blocks`。我们完全可以在本机 MySQL 写入真实律所模板块 + 本案合同 + 5 区保密备忘，实跑 `list_knowledge_bases` / `search_knowledge_base` / `knowledge_search` 端到端检验“模板召回准确 + 保密块 0 泄露”。此前偷懒只测了单测，下一步立刻补进本机实测。 |
| **第 3 层：三套外置中间件的真实语义排序质量** | **需连测试站或本机起对应 Docker** | 公司线上律所知识库依赖 **OpenSearch（L1）+ Neo4j 图谱（L3）+ Qdrant 向量（L4）** 与公司线上真实律所文档库。语义 Top-K 排序准不准、真实大库下的召回率与延迟，必须在测试站连真库实测。 |

---

## 六、如实盘点现状：已证明了什么，还没证明什么？

- **已证明的（上一轮 `26c382bb5` / `286c8a609` 实测）**：
  - 5 道自编/改编复杂对抗题（`FNC2`、`Z01`、`Y01`、`CN`、`HK`）均分从改造前旧 Litigation 的 **75.60** 提到 **98.40**（对公司标准版）/ **98.90**（对裸模型），总模型费降到公司标准版的 **1/4**（\$6.94 对比 \$27.83，省 75%），4 题耗时快于公司标准版。
  - 极简短案 `Y02` 提速 **8.16 倍**（617.6s 降到 75.7s）；纯非诉 `REDLINE` 调用诉讼工具 **0 次**；`CN` 宁澜补件最小变动做到 **0 漏改、0 误改**。
- **尚未证明的（最核心的真实缺口）**：
  - 上一轮在两个真正更难的公开 Benchmark 上测得太少、而且降了难度：`GLB` 只在新代码跑了**强行闭卷版** `GLBTZ`（53/78，还落后公司标准版 59/78），**55 份附件的 `VANTRA`（81 项）在新版根本还没跑**；`LegalReasonBench` 只跑了内部改写版 `FNC2`，没按官方原样附件和 128 分原表跑 `FNC` 原版，也没跑其余多轮案。
  - **结论非常直白**：在超复杂多附件、开网陌生法域、多轮翻盘这类真正高难公开题上，**我们目前还没有跑出显著高于公司标准版的分数证据**。接下来必须拿刚合入的最新版本（`4cea1120e`）正面迎战这些硬题。

---

## 七、如果团队认可这套设计逻辑：按 PRD 第 12、13 章验收标准的分步实测与改进计划

如果大家审阅后认可上面的 State Chart 和四套核心机制，接下来严格回到 PRD 第 12、13 章的验收标准，按下面四步推进，每一步写死“先测什么、通过标准是什么、没过改什么”：

### 第一步：正面攻坚两个高难公开 Benchmark 原题（本机全栈真模型，立刻执行）
- **先测什么**：
  1. **GLB `GLBTZ`（坦桑尼亚外国仲裁裁决执行，78 项官方原表）**：先跑**闭卷对照**验证新版提示词和 6 处修复是否把分数从 53/78 推过公司标准版 59/78；再跑**原版开网**，验证陌生法域查法与临时救济条文补齐后能否逼近官方 75/78 过线标准。
  2. **GLB `VANTRA`（新加坡 55 份附件分期付款争议，81 项官方原表）**：首次在新版全栈同条件正面对比 **Litigation vs 公司标准版**，重点考 55 份复杂附件大规模提取、`Tabular Review` 批量拉齐、保密信件识别与时间线/意见双交付。
  3. **LegalReasonBench `FNC` 第 1 轮原版（128 分官方原表 + 2 项各扣 30 分）**，并加测 1 道多轮原案（如 **`DCCA`** 检验多轮程序推理与跨轮不丢状态），同条件对比公司标准版。
  4. **本机知识库第 2 层实测 + 退步护栏**：补跑 MySQL 真实律所模板召回与 5 区防泄密端到端探针；保留 `HK`（核验工具报错从 22 大幅下降并保持 100/100）与 `REDLINE`（核验非诉 0 侵入）。
- **具体怎么改**：只要在 `GLBTZ`、`VANTRA` 或 `FNC` 上仍未超过公司标准版，逐条拆开失分明细（是漏读附件、表格提取不准、规则档案缺层、还是跨轮规划没触发），定向改对应模块和提示词并重跑，直到高难公开题真能稳定反超公司标准版。

### 第二步：补齐 PRD §12.2 开放联网查法 2×2 四格对照实验
- **再测什么**：固定模型、资料和预算，跑齐 PRD §12.2 规定的 4 组对照（A：Agent 提问 + 真实 Research Agent；B：Agent 提问 + 固定专家资料库；C：专家提问 + 真实检索；D：参考结果），并做消融检查（分别去掉双日期、独立盲查、事实状态分支，看每项是否真的提分）和投毒检查（注入失效判例、虚假引文、付费墙摘要看能否拦截）。
- **具体怎么改**：把“提问没问准”和“检索没搜到”彻底拆开。若是提问导致失分，优化 `litigation-research.md` 与问题单拆解；若是检索源导致失分，记录具体官方接口缺口并推进合规数据源接入。

### 第三步：回到 PRD §11 & §13.1 阶段 0，在公司测试站完成网页端全栈联调
- **再测什么**：给测试站账号补足额度后，部署到测试环境实测：真实律所知识库（OpenSearch / Qdrant / Neo4j）语义召回与 4/5 区隔离、多角色账号权限与撤权并发导出拦截、SuperDoc Word 原生修订协作、Redis 推送与线上积分扣费。
- **具体怎么改**：同步把尚未深拆的 `research_pro.py` 和 `bridge.py` 里剩余的诉讼耦合抽离干净，确保线上非诉业务零风险。

### 第四步：回到 PRD §12.3 & §13.1 阶段 2 上线终关（外部律师双盲验收）
- **最后测什么**：启用**未参与开发与调参的封存陌生法域案卷**（按 PRD §12.3 覆盖非拉丁文字大陆法/混合法域、多层法律体系、区域仲裁与临时仲裁），交由熟悉当地实务的两名外部律师独立双盲打分，统计 AI 初错、系统拦截、律师纠正和最终遗留四组数字。
- **具体怎么改**：严格执行 PRD §12.3 的 10 条一票否决红线（未核实推迟时效、来源不足写成无规则、未经授权改实质内容、虚构事实或引文、泄密、未经授权承认或放弃权利等），清零所有红线项并达到商定的试标门槛后，再进入律师试点开放。
