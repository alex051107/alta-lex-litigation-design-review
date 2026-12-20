# Alta Lex Litigation 全部 Bug、架构侵入与设计偏差完整清单（2026-12-21 封存终版台账）

- **代码分支与封存提交**：`feat/litigation-autonomous-agent-1218`（起点 `00448b872` 至封存提交 **`050cf4fb0`**，对照纯非诉公司原版 `0700dd19a` 与上游测试分支合入点 `6dc9e9596`；工作树干净，未推送远端，未部署测试站）
- **排查轮次与跨模型复核机制**：
  - **前期排查与共享去侵入（至 `1007d3f1d`）**：完成非诉与混合项目解耦、Zone 4/5 保密隔离、红队权限封堵、白名单检索与提示词三层重构，通过 Gemini Carbon 与 OpenAI Codex 跨模型审查。
  - **自主受控重构与四关治理（`07bccba14` 至 `050cf4fb0`）**：严格回到 66 页原始 PRD 与 `Routing.txt`，经多轮内部对抗组与 Claude Opus 4.6 辩论后落地四项运行控制杠杆：先减法恢复 5 个公司最敏感共享文件（`orchestration.ts`、`orchestration.md`、`router.md`、`delivery.md`、`vendor/sandbox.py`）至与 `6dc9e9596` 零差异并删除 `delivery-hooks.ts`；再逐一落地主控保底预算与并行查法熔断（`dcf180ee0` 至 `e2c51e1f1`）、客观 `VerificationReceipt` 与温和返修措辞（`7b03fa39d` 至 `a0a5934d1`）、只追加提示缓存架构（`6fcbf8f17`）、Codex `gpt-6.3-astra` 盲审 11 项问题全量修复（`2913b9f14`）、以及在线多语种分流接入 Vertex `gemini-2.5-flash`（`050cf4fb0`）。最终由 **Claude Opus 4.6** 无预置复核给出 **`PASS / MERGE`** 并通过 60 秒实机全栈冒烟 3/3。

---

## 一、P0 级严重缺陷与安全漏洞（共 22 项，全部已修复并实测通过）

### 1.1 非诉隔离与混合项目瘫痪类（6 项）

| 编号 | 发现轮次 | 问题现象与真实影响 | 精确源码位置 | 根因与最终修法（含提交号） | 实测验证结果 |
|---|---|---|---|---|---|
| **P0-01** | 第 1 轮（非诉解耦） | 同一项目“上午办仲裁、下午做非诉”全线瘫痪：下午普通合同审阅、写稿、导出 Word、HTML、分享、移出项目全部报 `LIT_PACKET_REQUIRED` 或 `PENDING_RELEASE_REVIEW` | `litigation_outbound.py`, `sessions.py`, `sharing.py`, `project_detach.py`, `artifacts.py`, `litigation.py`, `litigation_w2/release.py` | 旧代码只看“项目有没有诉讼台账”，没区分“本轮是不是诉讼任务”。改为拆开 `is_litigation_run`（本次是否诉讼）与 `needs_file_restrictions`（项目是否需保密隔离），非诉会话只拦 Zone 4/5 机密文件、完全放行公开合同审阅与导出（`d42d8afe9`, `407c661be`） | `test_w1_entry_decouple_security_http.py` 真实 MySQL 实测混合项目下午 NDA 读/写/HTML/分享/移出全 200 通过 |
| **P0-02** | 第 1 轮（反偷懒） | `Research Pro` 平台授权门槛形同虚设，每次普通聊天默认发放 `high_cost_capability` 且工具不弹确认卡 | `assistant_v2/backend/domain/mandates.py:24-38,121`, `worker/src/kernel/tools/metas.ts:331-335` | `ACTIONS` 常量里默认带上了 `high_cost_capability`。已从默认权限列表删除，改由平台显式授予或弹窗确认，并修补测试不再用假删权自证（`d42d8afe9`, `407c661be`） | 真实 MySQL + Worker `litigation-research-auth.test.ts` 全绿 |
| **P0-03** | 第 1 轮（非诉解耦 + 工具性能） | 只要项目含 1 份受限文件，`bridge.py` 就完全绕开公司四层语义检索，退回按 ID 截断前 60/96 条且扔掉 >12 字母英文词的残缺 SQL，连带把公司公共律所知识库也降级 | `assistant_v2/backend/infrastructure/v1/bridge.py:1106-1113,1317`, `tools/knowledge.py:249-252` | 没有把排除名单转成正向允许白名单 `file_ids` 传给 `KnowledgeFacade`。已改为直接传正向允许名单给四层引擎，仅作用于项目文件不波及律所公共库，并同步修好 SQL 兜底长词与排序（`070be6c5b`, `5eadf5fa6`） | `test_w1_search_research_fixes.py` + `test_preretrieval_and_minimal_pairs.py` 全绿 |
| **P0-04** | 第 1 轮（运行回归） | Worker `router-tools.ts:266` 缺少空值保护，导致 74 条非诉 `review-named-delivery` 与 `review-implicit-room` 测试失败 | `assistant_v2/worker/src/kernel/tools/router-tools.ts:266` | 直接读取可空字段属性抛 `TypeError`。已加安全空值判断（`d42d8afe9`） | Worker 全量 168 文件实测原 74 败全部转绿 |
| **P0-05** | 第 2 轮（Opus P0-1） | 混合项目已有诉讼台账时，新开会话只要没命中非诉白名单（如客户融资邮件、公司章程审阅、公司法检索、尽调摘要、导出 Word），11 句里有 8 句被误拉进诉讼 | `assistant_v2/backend/application/litigation_entry.py:483-484` | 合流时误把 `active_matter=True` 直接当成 `active=True`。已恢复 `active_matter` 只打 `litigationMatterActive=True` 守住机密文件，新会话仅在明确争议/续办/本案指令时进入诉讼（`ec72cf75c`, `b2a54a347`, `5fcb2ea22`） | 经 Opus 5 轮未公开探针验证：42/42 非诉反例在混合与纯非诉项目均 0 误拉 |
| **P0-06** | 第 2 轮（MySQL P0-1/2/3 + 保全） | 合流后出现四处阻断退步：① 待识别扫描件被当成机密文件拦死 `lit_recognize_pending`（18 败）；② 保护令错读 `mandate.get("device")` 拦死授权律师；③ Markdown 转 Word 下载在渲染前核哈希报 409；④ 活跃保全下新开会话问“改成不留存模式”未触发 `litigation_retention_required` | `litigation_outbound.py:88,233`, `artifacts.py:437-459,532`, `inputs.py:267,351`, `litigation_notice.py:17-34` | ① `restricted_file_ids_for_run` 尊重 `_SCREENING` 识别上下文；② 设备号改用 `device_of(run)`；③ 导出格式先渲染拿到真实 Word 字节再核对放行哈希；④ `check_preservation` 在 `needs_file_restrictions` 为真时全项目拦截不留存模式，仅弱点提醒限诉讼任务（`ec72cf75c`, `26c382bb5`） | 全部 21 条后端真实 MySQL 失败用例 100% 转绿 |

### 1.2 红队安全、Zone 4/5 保密防泄密与权限越权类（10 项）

| 编号 | 发现轮次 | 问题现象与真实影响 | 精确源码位置 | 根因与最终修法（含提交号） | 实测验证结果 |
|---|---|---|---|---|---|
| **P0-07** | 第 1 轮（红队 A1） | `project_get_file_info` 与 `project_get_file_access` 零拦截泄露 Zone 5 机密文件的 AI 长摘要与签名下载链接 | `tools/project_context.py:235-312`, `files.py:704-727` | 未接入 `main_restricted_source_refusal` 与受限清单剔除。已统一拦截并屏蔽受限文件详情与列表（`d42d8afe9`, `407c661be`） | `test_w1_entry_decouple_security_http.py` 实测拦截通过 |
| **P0-08** | 第 1 轮（红队 A2） | `memory-preload.ts`、`memory.py` 与 `knowledge.py:memory_read` 对 Project Memory 零过滤，自动把 Zone 4/5 底线注进主助手；`memory_commit_change` 无诉讼筛查 | `worker/src/kernel/memory-preload.ts`, `tools/memory.py`, `tools/knowledge.py`, `tools/service.py` | 仅子助手带 `packet` 时跳过记忆预加载，普通读写路径漏审。已统一接入受众与 Zone 4/5 过滤并给 `memory_commit_change` 接上筛查（`d42d8afe9`） | `test_lit_w4_memory_source_http.py` 5/5 全绿 |
| **P0-09** | 第 1 轮（红队 A3） | 律所知识库直查工具 `library.py` 的 `search_knowledge_base`、`search_knowledge_file_catalog`、`get_knowledge_block` 无视受限文件与特权清单 | `assistant_v2/backend/application/tools/library.py:141-300` | 只查了 `file_visible`，未拼受限排除集也未查 `main_restricted_source_refusal`。已全路径补齐（`070be6c5b`） | `test_w1_search_research_fixes.py` 全绿 |
| **P0-10** | 第 1 轮（红队 A4/A5 + 第 2 波） | ① 同项目切非诉或关闭技能目录时 `litigationMatterActive` 丢失导致子助手与读搜保护失效；② `research_pro.py` 只看 `mandate.litigation` 导致自然语言进诉讼或混合项目绕过 `guard_outbound`；③ `PrivilegeTag(basis="none") != "none"` 误判普通文件为特权 | `litigation_entry.py:465-483`, `litigation-delegation.ts:145-150`, `research_pro.py:961-978`, `litigation_outbound.py` | 技能目录为空时仍做轻量台账检查保留 `matter_active`；`research_pro` 改按 `needs_file_restrictions` 或活跃台账强制脱敏；修正 `PrivilegeTag.basis` 与 `PrivilegeSuggestion.tag.basis` 判断（`d42d8afe9`, `3522d6546`, `794d848be`, `ec72cf75c`） | 恢复真实建台账 Zone 5 测试（`test_lit_entry_isolation_http.py`）与 Opus `probe_entry.py` 全过 |
| **P0-11** | 第 1 轮（红队 A6/A7） | `sandbox_compute` 与 `docx_apply` 传 `audience="internal_team"` 可跳过放行门禁与防泄密扫描；成品 `/versions/{v}` 和 `/preview` 不调 `permits_download`，审批作废后仍可读全文和 PDF | `tools/litigation_outbound.py`, `artifacts.py`, `litigation_w2/release.py` | 内外受众扫描与查看预览接口漏接 `permits_download` 与 `privilege_leak_scan`。已全路径补齐，审批作废后查看、预览、下载统一拦截（`d42d8afe9`, `3349a81fe`, `ec72cf75c`） | `test_w1_entry_decouple_security_http.py` 与 `test_lit_v11_lane3b_review_docx_release.py` 全绿 |
| **P0-12** | 第 1 轮（红队 + 反偷懒） | `lit_apply_ops` 执行 `open_ticket` 开研究工单时未扫描 `decision_maker`、`fact_status` 等字段，客户真名与保密底线原样写入台账并交给研究子助手 | `assistant_v2/backend/application/tools/litigation.py:1908-1924` | 漏接 `service.research_query` 脱敏筛查。已恢复并在开票前拒收真名和受限信息报 `LIT_RESEARCH_CONTEXT_BLOCKED`（`070be6c5b`） | `test_w1_search_research_fixes.py` 实测拦截通过 |
| **P0-13** | 第 1 轮（红队 1c） | `cross_border.py` 与 `litigation_w2/release.py` 硬编码中国内地默认法域，欧盟、英国、德国、新加坡、香港、美国、坦桑尼亚跨法域出境全部漏报 | `biz/litigation/areas/release/cross_border.py` | 只写了中国内地简短正则且缺少非境内法域规则。已重构为可配置全球多法域规则表（含 CN/EU/DE/FR/GB/SG/HK/US/TZ 与通用陌生法域兜底）（`3349a81fe`, `b4e4c9f6e`） | `test_w1_domain_ledger_regressions.py` 9 组多法域用例全绿 |
| **P0-14** | 第 1 轮（红队 1d） | `authority.py` 允许 `lead_inhouse` 越权授出 `lead_counsel`，且主办律师过期后普通 `team_member` 可自举升级成 `lead_counsel`；`SetPrivilegeOp` 降级缺保护 | `biz/litigation/authority.py`, `biz/litigation/ledger/ops.py` | 授权升级判断未校验授予者自身角色与过期状态。已堵死越权授出和过期自举升级，收紧降密门禁（`3349a81fe`, `b4e4c9f6e`） | `test_w1_domain_ledger_regressions.py` 权限红队用例全绿 |
| **P0-15** | 第 1 轮（红队 1d） | `use_direct_instruction` 多语种数字与安全严重缺陷：`USD 1.250 million` 错算成 12.5 亿、`¥5,000,000` 错标 CNY、`€ 50 mille` 错算成 50 欧元、漏查原件全块核实、放行 `"Also admit delivery."` 等额外自认句与西语保留条件 | `biz/litigation/areas/intake/filing_instruction.py` | 正则过于粗糙且漏校验原件已核实状态和主体匹配。已补全多语种千分位/小数点/币种识别、原件核实与主体校验、严禁附加自认直锁（`3349a81fe`, `b4e4c9f6e`） | `test_w1_domain_ledger_regressions.py` 12 组多语种用例全绿 |
| **P0-16** | 第 1 轮（红队 1a/1b） | ① `untrusted_material` 未转义结束标签可单行逃逸；② 保护令传入 `uid=None` 时放行；③ `SnapshotStore.get_bind` 吞异常；④ Word 导出漏扫 `docProps` 和 `w:fldSimple` 隐藏域元数据；⑤ `project_retrieval_blocked` 把通配符 `*` 塞进 SQL 且漏拦子包 | `litigation_outbound.py`, `litigation_views.py`, `biz/litigation/areas/release/word_scan.py`, `storage/snapshots.py` | 逐一补齐标签转义、保护令 `uid=None` 默认闭门、异常不再静默吞掉、Word 隐藏域与属性元数据全扫、以及通配符拦截（`407c661be`, `5eadf5fa6`, `b4e4c9f6e`, `794d848be`） | `test_w1_domain_ledger_regressions.py` 与 `test_w1_search_research_fixes.py` 全绿 |

### 1.3 实战办案断路与误杀类（6 项）

| 编号 | 发现轮次 | 问题现象与真实影响 | 精确源码位置 | 根因与最终修法（含提交号） | 实测验证结果 |
|---|---|---|---|---|---|
| **P0-17** | 第 1 轮（PRD 实案） | `FNC2` 美国局部改稿断路导致历史只得 47 分：`.txt` 底稿无 `CHAT_TEXT` 改稿路径、无 `PRESERVE` 逐字校验、无 `REVISE` 反占位拦截、任务书锁后缺 `draftHandoff` | `biz/litigation/areas/release/__init__.py`, `biz/litigation/placeholders.py`, `tools/litigation.py` | 局部改稿逻辑只覆盖 Word 文件且放行检查未核对保留段与占位符。已打通 `CHAT_TEXT` 改稿、脱敏传递律师改稿指令、补齐 `draftHandoff` 与保留/修订刚性核对（`3349a81fe`, `b4e4c9f6e`, `69936560e`） | `tests/litigation/` 920 条全绿；实时真模型 `FNC2` 实测见文档 03 |
| **P0-18** | 第 2 轮（Opus P0-2 + P1-1 + P1-C/D） | 占位检查与改稿归属过宽/漏检：① `has_substantive_text` 子串误杀 6/9 正常法律句子（含 `"not provided"`、`"to be determined"`）；② 误扫 `PRESERVE` 段落导致含 `"to be determined at trial"` 的改稿永久卡死；③ 漏传 `brief_id` 时多任务下跳过改稿检查或误拦无关编号陈词 | `biz/litigation/placeholders.py`, `biz/litigation/areas/release/__init__.py` | `has_substantive_text` 恢复只认空白与整段占位；`PRESERVE` 只查逐字一致绝不扫占位；`REVISE` 严格拦截空白和占位（仅豁免引号内证据原话 `(TBD)`）；省略 `brief_id` 按引用文件、保留段、40% 锚点重合度或占位特征精准归属（`9aadc9057`, `b2a54a347`, `4d4fb12ab`） | Opus `probe_ph` 9/9、`probe_amend` 5/5、`probe_amend2` 14/14、`probe_amend3`、`probe_round3` 全过 |
| **P0-19** | 第 1 轮（PRD 实案） | 香港仲裁 `HK` 初步答复藏有 6 重隐蔽门槛且 3 个关键字段未写进手册，模型撞墙后被迫只交 8 点提纲丢 10 分 | `biz/litigation/areas/intake/routing.py`, `biz/litigation/areas/intake/__init__.py`, `skills/main/litigation/SKILL.md` | `is_notice_answer` 过窄（不认 ICC、括号机构名、长横线、中文双破折号、版本号），且缺失字段静默报笼统错。已放宽全球通知答复标题识别、自动关联弃权检查、返回精确缺失诊断并写入手册（`3349a81fe`, `9aadc9057`, `b2a54a347`） | Opus `probe_notice` 14/14 + 中文双破折号全过；实时 `HK` 实测见文档 03 |
| **P0-20** | 第 1 轮（工具性能） | 非诉 `research_pro` 遭遇三连击：K3 费用双倍计费（`0.10` vs `0.05`）、`"SICC Judgment"` 被子串误改成 `icc_rules_2021`、强制注入争议解决提示词与中文 `"反向检索"` | `tools/research_pro.py`, `biz/legal_research/react_research.py`, `research_prompts.py` | 仅对诉讼工单修了计费、别名用宽松子串匹配、无条件拼争议提示。已修复全路径计费、改词边界匹配、严格区分诉讼与非诉研究提示并改为纯英文（`070be6c5b`, `5eadf5fa6`） | `test_w1_search_research_fixes.py` + `test_lit_research_pro.py` 全绿 |
| **P0-21** | 第 1 轮（反偷懒） | 表格审阅断层：`SKILL.md` 教模型传 `allowPartial=true`，但 Worker 工具参数表没声明该字段导致调用必败；后端正则只认中文 `引文：`/`陈述方：` 导致英文表格审阅跳过引文防伪校验 | `worker/src/kernel/tools/litigation.ts:55`, `tools/litigation_modules.py:625-637` | 前后端契约未同步。已补齐 `allowPartial` 参数定义、改为中英双语+复数+管道单元格解析并改批量读单元格消除逐行查询（`070be6c5b`, `5eadf5fa6`, `9aadc9057`） | `test_w1_search_research_fixes.py` + Opus 标签核验全绿 |
| **P0-22** | 第 1 轮（工具性能） | 扫描 PDF 误送转 Word 600 秒超时仍有 3 处漏口：漏掉 `review` 子助手、漏掉未挂附件清单的项目 PDF、`fileUtils.py` 同步 OCR 转换无超时取消且顶层导入 `docToDocxConverter` 拖垮无依赖测试 | `worker/src/kernel/tools/service.ts`, `tools/docx.py`, `utils/fileUtils.py` | 仅挡了 `drafting` 带附件路径。已全路径拦截 `drafting`/`review` 与项目 PDF 误转、保留 `pdfTemplate: true` 例外、给同步转换补超时取消与延迟导入（`070be6c5b`, `5eadf5fa6`, `3522d6546`） | `test_w1_search_research_fixes.py` + `tests/litigation/` 全绿 |

---

## 二、P1/P2/P3 重要修复、反偷懒清理与第 3 轮真模型实测回修清单（共 26 项，全部已修复）

| 编号 | 级别 | 类别 | 问题摘要与精确修复 | 提交号 |
|---|---|---|---|---|
| **F-01** | P1 | 非诉入口 | 纯翻译诉讼文书、签约前保函/SPA/保密协议、公司台账（合同台账/用印台账/资产台账）、案例研究、问卷 respondent、税务/版权/竞争上诉庭判例研究及议程程序顺序被误拉诉讼 -> 调整优先级与高精准词边界，42 条非诉反例全入长期回归测试 | `d42d8afe9`, `ec72cf75c`, `b2a54a347`, `5fcb2ea22` |
| **F-02** | P1 | 非诉工具 | 通用 Worker 非诉工具面板暴露 13 个 `litigationGate` 字段与 3 处诉讼描述（含 `governed.ts:291` 诉讼看图句）-> 从源头删去 `governed.ts:291` 诉讼句，非诉裁剪全部诉讼字段且不改写运行期对象，原样跑绿 `task-state-tools.test.ts` 与 `w1-entry-decouple.test.ts` | `d42d8afe9`, `ec72cf75c` |
| **F-03** | P1 | 非诉负载 | `model-limits.ts` 把全局 `V2_AZURE_GPT62_SESSION_AFFINITY` 改为默认开启影响全公司非诉负载 -> 恢复 `=== "1"` 显式开启，评测与诉讼配置可按需开启 | `ec72cf75c` |
| **F-04** | P1 | 通用提示 | `worker/prompts/agents/main.md:3,10` 残留诉讼路由与单题规则 -> 彻底移除，改为中性读到强程序附件时由 `files.py` 温和提示 `litigationEscalationHint` | `d42d8afe9`, `e9f355f6c` |
| **F-05** | P1 | 研究工单 | PRD §9 自由 `dict` 放飞非法状态与法域层级、盲查未核对语种/层级/裁判机构、`disabledDimensions` 未设白名单、`ACCEPTED_FOR_FILING` 漏引证核查 -> 全部改为强类型枚举模型、白名单校验与严格盲查一致性 | `070be6c5b`, `5eadf5fa6` |
| **F-06** | P1 | Kimi 抓取 | Kimi 网页并发抓取被放宽到非诉讼和混排轮次打坏 `test_lit_pro_same_turn_fetch.py` 3 条上限断言 -> 恢复仅限诉讼工单纯 `fetch` 轮次双页并发，原样 9/9 全绿 | `9aadc9057` |
| **F-07** | P1 | 写入摩擦 | `lit_apply_ops` 遇非数字错首条即停、缺可执行中文指引、中文量词与管道表千分位逗号误杀、并发冲突未映 `LIT_STALE_REVISION`、MySQL 事务内保存快照报 1305 保存点错 -> 同批全量收集报错、补指引、放宽合理归纳量词与千分位、快照改独立连接保存 | `3349a81fe`, `b4e4c9f6e`, `69936560e` |
| **F-08** | P1 | 回执减往返 | `lit_ingest_sources` 缺角色概览、`open_task`/`set_pack`/`waive_pack` 缺 `pipeline` 和最新 `taskRoutes`、逼着模型反复查 `lit_workflow(view="status")` -> 全部合并随回执返回 | `3349a81fe`, `b4e4c9f6e` |
| **F-09** | P1 | 规划与时效 | ① `signals.py` 漏调 `capacity_checks` 忽略因前提变更重开的步骤；② 撤回管辖卡未联动重开任务包与时效评估；③ 全球时效盲查漏子问；④ `LIT_PLAN_PREDECESSOR_OPEN` 不点名阻塞里程碑 -> 全部补齐 | `3349a81fe`, `b4e4c9f6e`, `9aadc9057` |
| **F-10** | P1 | 对抗与关联 | 红蓝攻防补齐双视角与多键 `MAX_ROUNDS` 控制；放行跨程序关联体手动冲突登记不再被 `LIT_AFFILIATE_NOT_SAME_PARTY` 误杀；修好 `test_lit_indirect_positions_http` 与 `test_lit_notice_paragraphs_http` 段落对齐（5 败全转绿） | `3349a81fe`, `b4e4c9f6e` |
| **F-11** | P1 | 提示词瘦身 | 40,304 字巨型重复手册 + 7 块跨文件复读 + `review-context.ts` 无 `section` 首读不去重 -> 主提示压减 55.5%、全套英文提示 0 中文、手册重组为 `1+3` 卡片（首读 7,293 字）、修好去重并锁死非裁判角色不可读裁判卡 | `e9f355f6c`, `855b4ed5d` |
| **F-12** | P1 | 反偷懒清理 | `litigation_stage0_eval_harness.py` 硬编码假三方分数 `0.58/0.74/0.92`、`test_lit_autonomous_perturbation_http.py` 与 `test_unit3_friction_and_security.py` 含 `SimpleNamespace` 假沙箱与自写自验 -> 全部替换为真实代码路径与真实 MySQL 验证，干跑明确标 `live_model_verified=false` | `3522d6546`, `794d848be` |
| **F-13** | P1 | 依赖兼容 | `mcp 2.3.0` 升级导致 `mcp_pdf_server.py` 启动崩溃（22 条 `test_lit_pro_aux_fetch` / `test_lit_pro_report` 全败）与 `kimi_engine` 静默吞 `AttributeError` -> 补齐 `mcp 1.x/2.x` 兼容层并停止静默吞错，41 条全绿 | `070be6c5b`, `3522d6546` |
| **F-14** | P2 | 提示词协同 | `litigation-drafting.md` 提醒缺证人材料处与放行反占位检查打架 -> 明确把待补项写进独立律师核查附注，绝不在 `REVISE` 正文留占位 | `9aadc9057` |
| **F-15** | P2 | 英文断言同步 | 4 份后端研究测试共 5 处过时中文 `"反向检索"` 断言 -> 同步为英文 `"Contrary authority"` | `9aadc9057` |
| **F-16** | P2 | 入口补盲 | 补入纯争议高频词 `cross-examination`、`reply submission`、`rejoinder`、`the tribunal's procedural order`、`Procedural Order No. N`、`submission to the tribunal`、`opposing side produced`，真争议识别率显著提升且非诉 0 误伤 | `4d4fb12ab`, `5fcb2ea22` |
| **F-17** | P2 | 依赖版本后缀 | `litigation_outbound._bare_id` 曾截断带冒号前缀的文件 ID（如 `kb:secret_doc_1`）-> 仅去除尾部 `@ver` / `:vN` 版本后缀 | `794d848be` |
| **F-18** | P3 | 表格标签 | 英文表格审阅兼容复数 `Speakers:`/`Quotes:`/`Quotation:`/`Quotations:` 及管道单元格 `| Speaker: ... |` | `9aadc9057` |
| **F-19** | P3 | 研究语言代码 | `litigation-research.md` 与 `SKILL.md` 的 `research_and_deadlines` 卡明确 `local_language` 使用 ISO 代码（如 `en`、`de`、`zh`、`pt-BR`） | `9aadc9057` |
| **F-20** | P3 | 描述准确 | `lit_apply_ops` 工具说明澄清 `planning.reopen` 为只读回传结果字段，避免模型误当成入参提交 | `9c50d3bd0` |
| **F-21** | P1 | 批错字段路径（第 3 轮实测） | `HK` 与 `Y01` 真模型实跑中多操作批次遇到 Pydantic 校验失败时，`service.py` 丢弃字段路径并输出无字段名的 `[Field required]：Field required`，迫使模型在 `HK` 连续盲猜重试 31 次 -> 新增 `_safe_validation_issues` 安全提取精确字段路径与静态约束（绝不回显原始输入值和保密串），并补 `LIT_REPLY_NOT_ANSWERED` 指引与 `lit_apply_ops` 核心字段说明，`HK` 写入报错直接腰斩（`31 -> 15`） | `472c9b028`, `6a5f32a76` |
| **F-22** | P1 | 初步答复与机构前缀（第 3 轮实测） | `HK` 首轮把标题写成带仲裁机构前缀的独立答复时，`is_notice_answer` 未识别导致报 `deliverable_kind_not_preliminary_notice_answer`，且 `LIT_BRIEF_OUTPUT_LEVEL` 仅打印英文代号缺操作指引 -> 支持 HKIAC/SIAC/ICC/LCIA/UNCITRAL 等机构与规则前缀并补充中文可操作缺失前提说明；重测 `HK` 首轮与次轮双双交付完整英文 Answer 拿 `100/100` 满分 | `472c9b028`, `286c8a609` |
| **F-23** | P1 | 正则回溯卡死（第 3 轮 Opus 拦截） | 第 3 轮跨厂商复核发现 `is_notice_answer` 机构年份与条文正则在重复 `art 20202020 ` 25 次（326 字）时回溯卡死超 60 秒 -> 数字项全部加 `(?!\d)`、中文前后缀与括号白名单改原子组 `(?>...)` 并前置 512 字符护栏；实测 37 组 500 字对抗输入最慢仅 0.188 毫秒 | `6a5f32a76`, `286c8a609` |
| **F-24** | P1 | 括号合并文书绕过与英文假阴性（第 3 轮 Opus 拦截） | 第 3 轮跨厂商复核先后抓出两处边界问题：① 任意剥离 64 字括号使 `(and Counter-Claim)`、`(with Chinese internal memo)`、`（附中文内部意见）` 绕过初步答复限制；② 英文前缀改原子组后误拒 `English Answer to Notice of Arbitration` -> 括号改为严格白名单、禁用词补全反诉/抵销/意见/备忘/实体答辩、英文前缀恢复普通分组并把全部 19 反例与 32 正例入长期回归 | `6a5f32a76`, `286c8a609` |
| **F-25** | P1 | 表格分页契约（第 3 轮实测） | Worker 的 `lit_tabular_bridge` 参数表允许 `limit`/`offset`，但后端 `TabularSyncArgs` 继承 `ReadArgs` 未继承 `PagedArgs`，导致 `Y01` 轮询 `summarize_status` 报 `limit: extra_forbidden` -> 改为继承 `PagedArgs` 并在工具描述澄清 `mode=summarize` 与 `mode=import/export` 分工，真模型 `HK` 重测成功打通真实 Vertex `Tabular Review` 并写回已核验台账记录 | `472c9b028` |
| **F-26** | P2 | 改稿归属提示（第 3 轮 Opus 建议） | `check_amendment_integrity` 省略 `brief_id` 触发结构匹配报错时，在首条缺陷中附带命中的任务书编号与显式传 `brief_id` 提示，避免同案另一份编号文书排查困难 | `472c9b028` |
| **F-27** | P0 | 共享代码去侵入与工具隔离 | 清除 `research_prompts.py` 脆性切片、`legal_search/prompts/utils.py` 与 `kimi_client.py` 中文前缀补丁（改为 `biz/legal_search/prompts/litigation/` 独立模板）、`sessions.py` 原始诉讼 SQL（迁至 `litigation_ext/hooks.py`）；移出共享 `tools/` 下的单法域与诉讼文件并清理 `tools/search.py` 特定法域硬编码；将 Worker 104 个通用工具上的 `litigationGate` 迁入按需挂载扩展 `src/kernel/litigation/tool-extensions.ts`，并将交付辅助逻辑抽离至 `src/kernel/litigation/delivery-hooks.ts` | `2ed5dff70`, `20757c88d`, `7e475825b` |
| **F-28** | P0 | 提示词三层重构与长答卷状态修复 | 保留公司 4 份非诉主提示词零改动；新建 `prompts/litigation/craft-rules.md` 并重写 4 份独立英文诉讼角色提示词（覆盖 66 页 PRD 9 类规则档案、案卷基准日 `as_of`、双轨法域、临时保全、PRD 10.3/10.8/10.9 与表格审阅降级兜底）；修复 `litigation-review.md` 匿名裁判泄露词；修复完整长答卷被内部残余检查误标 `settled_warning` 及超长截断丢失前稿的问题 | `20757c88d`, `7e475825b`, `da7eb99f5` |
| **F-29** | P1 | 运行时 6 项根因与 Codex 7 项边界修复 | ① 表格审阅空召回或被拒时提供 `TABULAR_NO_SOURCE_BLOCKS` 结构化降级指引并避免误改非诉大文档路径；② 统一 `routing.py` 与 `intake` 管辖挂起与 `preliminary_notice` 显式开关；③ 扩充可重算 Excel 公式白名单；④ `decisions.py` 绑定 `card_id`/`interaction_id`、保留小数点精确匹配并保持批量回复顺序；⑤ `fact_check.py` 兼容中文结构短语与无回溯线性扫描；⑥ `deadlines/urgent.py` 全球化并补每任务时效未查提醒 `limitationCheckPending` | `b4a393661`, `7e475825b`, `da7eb99f5` |
| **F-30** | P1 | 高难诉讼错题反思通用修复 | ① `lit_check_deadlines` 区分 `explicit`、`env_configured`（`LIT_AS_OF_DATE`）与 `host_clock_fallback`，仅在误用宿主机日期时给出告警；② 补齐 `litigation.ts` 中 `open_task`/`set_pack`/`upsert_event` 字段说明并在 `_normalize_model_op` 安全归一化 `task_id`/`pack_id`/`item.id` 及枚举大小写（不削弱任何权限与保密检查）；③ 在 `craft-rules.md`、`litigation-main.md`、`litigation-review.md` 补齐跨文件引注/日期/印章核验、显式无依据声明、客户格式与明确建议遵循、条件化宣誓书取证建议与控制性先例/统计口径纪律 | `896e20db8`, `1007d3f1d` |
| **F-31** | P0 | 自主受控重构与共享文件还原 | 删掉挂在通用交付路径上的 `delivery-hooks.ts`，恢复 `orchestration.ts`、`orchestration.md`、`router.md`、`delivery.md`、`vendor/sandbox.py` 至与上游 `6dc9e9596` 零差异；按 `git log --first-parent` 保留同事上游合并提交，不误删既有修复 | `07bccba14`, `3cdd03c7e`, `7b03fa39d`, `2913b9f14` |
| **F-32** | P0 | 主控保底预算、并行查法熔断与反过滤措辞 | 新增 `budget-flow.ts` 为主控保留不可被子任务挤穿的终稿额度，限制子任务收尾不得突破 `parentReserveUsd`；新增 `delegate_research_batch` 原子熔断与出站脱敏，消除 `MEDTEK` 2400 秒超时；把 `delivery-check.ts` 全大写施压句改为平静客观表述，消除 Azure `content_filter` 误拦截 | `dcf180ee0`, `836026ac6`, `a0a5934d1`, `2913b9f14` |
| **F-33** | P0 | Azure 显式提示缓存断崖修复 | 临时 `beforeRequest` 尾消息因下轮消失破坏 Azure 末消息缓存锚点，导致 `GLBTZ` 主控缓存命中率从 `59.6%` 跌至 `10.7%`、单次费用翻倍。改为只追加历史、抑制单次读文件引发的上下文变更、跨轮增量在入口冻结一次并设 256 条缓存上限，命中率恢复至 `66.4%`（`GLBTZ`）与 `85.0%`（`HK`） | `6fcbf8f17`, `2913b9f14` |
| **F-34** | P0 | Codex 盲审全套安全、契约与在线多语种分流 | 修复 `session_files_list` 密级与分页漏过、未识别扫描 PDF 的第 1 页在线看图筛查（仅缓第 1 页保留整本复筛）、英联邦 `(sealed)` 盖章法院命令误拦、`verification-receipt.ts` 绑定最新稿与审阅读痕、多轮 `v1->v2->v1` 回退识别、出站源文集合统一闭门、`Hong Kong Cap 32` / `section 10k` 金额误报、`batch-review` 哈希绑定；在 `litigation_entry.py` 接入 Vertex `gemini-2.5-flash` 在线多语种分类器实现 10/10 准确分流 | `2913b9f14`, `050cf4fb0` |

---

## 三、封存留出盲测揭出的 4 项下一轮优先修复与既有基线说明（如实交代，绝不隐瞒）

1. **封存版本 `050cf4fb0` 上由 4 道留出盲测新发现的产品问题（遵守防污染原则未事后洗分，已转入下一轮待办 `reflect_backlog_20261221.md`）**：
   - **公开法律文献误判为 Zone 5 和解密级（`DALGARNO` 掉 5.34 分）**：`litigation_file_security.py` 仅凭文中讨论 `"without prejudice"` 或 `"settlement offer"` 就把 10 份公开英国判例、法条、指引和首轮法院命令锁进 Zone 5，需将“公开法源/判例/法院命令”与“当事人密件”拆开建模。
   - **Word 文档内嵌多张扫描图片无法按页看图（`CERTIORARI` 8 次看图被拒）**：`files.py:524` 仅允许 `.pdf` 使用 `image:pN` 按页看图，导致包含 7 张扫描页图、纯文本仅 29 字节的 `1774361815-orderpdf.docx` 无法被模型查看，需扩展到 `.docx` 内嵌媒体图并复用统一保密筛查。
   - **无豁免执业利益冲突的硬停手顺序倒置（`SENDA` 输给裸模型 27.8 个百分点）**：主控虽查出对方 `Brezo` 是本所活跃客户，但受“存在未决风险时仍输出内部草稿”提示词牵引，先写了实质意见与接受函才附冲突提醒，需在主控顶部把“无豁免重大利益冲突立即停草稿”设为最高优先级硬规则。
   - **超长回复缺少客户词数与附件形态核验（`VANTRA` 第 5 步比第 3 步低 11.17 分）**：第 5 步把 86,962 字全堆进聊天正文且 0 附件，超过客户明确要求的 650 词备忘录上限，需在复核与评测检查脚本中同时校验明确篇幅和附件形式要求。
2. **既有基线原有失败（与本次 Litigation 改造无关，确认 0 新退步）**：
   - 后端非诉讼既有 6 项旧败（在基准提交 `6fcbf8f17` 与前序基线上已存在）：`test_session_materials.py` 3 项、`test_platform_tools_inmemory.py` 1 项、`test_platform_isolation.py` 1 项、`test_tickets_and_billing.py` 1 项；本机未装 `pycrdt` 协作库导致 `REDLINE` 中 `review_room_read` 出现 2 次环境报错。
   - Worker 既有 4 项环境跳过，核心编译态测试 `55/55`、Vitest `219/219`、`tests/litigation/` `996/996`、真实 MySQL HTTP `97/97` 均全部通过。
3. **尚未在公司测试站验证的线上能力**：
   - OpenSearch + Qdrant + Neo4j 四层语义知识库实测、Linux 隔离计算容器、线上多账号权限、SuperDoc 协作审阅、真实律所利益冲突库、企业日历推送，以及 PRD 第 12.3 节两名当地执业律师双盲人工验收，均留待下一阶段在公司测试站与真实律所环境中完成。
