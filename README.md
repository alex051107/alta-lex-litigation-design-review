# Alta Lex 全球诉讼与仲裁（Global Litigation & Arbitration）设计与验收审阅仓

本仓库为独立私有审阅仓，用于集中展示 Alta Lex 全球诉讼与仲裁模块回到原始 66 页 PRD 后的最终架构设计、提示词全文、核心控制模块、10 道高难公开真题（含 4 道封存留出题）三方实测结果，以及跨模型对抗辩论与复盘记录。本仓库不改动公司主代码库，也不包含任何密钥或线上环境配置。

当前对应封存分支为 `feat/litigation-autonomous-agent-1218`，封存提交 **`050cf4fb0`**（对照未做诉讼改造的公司原版 `0700dd19a` 及上游测试分支合入点 `6dc9e9596`）。

---

## 一、核心进展摘要

1. **回到自主办案加运行受控的原始设计**。拆除写死办案顺序的僵化流水线与强制台账，把法律判断交还给独立诉讼主控。同时用四项运行期控制杠杆（轻量工作记忆与只追加提示缓存、并行阅卷与匿名并行查法、主控保底预算、独立只读复核与客观回执校验）稳住质量、速度、费用和安全边界。
2. **公司原有非诉业务零侵入**。5 个最敏感的公司共享核心文件（`orchestration.ts`、`orchestration.md`、`router.md`、`delivery.md`、`vendor/sandbox.py`）与 4 份公司非诉主提示词全部还原为与上游 `6dc9e9596` **0 行差异**，并整体删除过渡文件 `delivery-hooks.ts`。在开启诉讼权限的生产配置下，纯非诉合同修订 `REDLINE` 与混合项目下午保密协议 `MIXED_NDA` 调用诉讼工具均为 **0 次**，Zone 5 密件与撤权文件 **0 泄露**。
3. **10 道高难真题三方同尺实测全部归档**。全部 13 场诉讼与回归运行实现 **100% 有效交卷（0 超时、0 崩溃、0 内部工具标识泄露）**，10 道中英西语委托在线分流 **10/10 准确**（均值 2.2 秒）。在 `GLBTZ`（闭卷 92.31% / 开网 94.23%，快 2 倍）、`MEDTEK`（83.33%，快 3.8 倍且省费 4.3 倍）、`DCCA`（五轮稳跑，公司版崩溃）与留出题 `VICAR`（领先裸模型 45 分，公司版崩溃）上明确领先公司标准版与裸模型。
4. **4 道封存留出盲测如实暴露 4 项可修根因**。严守拆封后不洗分铁律，如实记录公开法律文献误判 Zone 5 密级（`DALGARNO`）、Word 内嵌扫描图片暂不支持按页看图（`CERTIORARI`）、无豁免利益冲突未优先硬停手（`SENDA`）、以及超长正文突破 650 词上限（`VANTRA` 第 5 步）四项根因，已全部建档转入下一轮待办。

---

## 二、审阅文件导航

### 1. 完整架构、实测与复盘文档（`reports/`）

- [完整架构与设计理念说明](reports/02-Litigation最终产品架构与设计理念说明.md)
- [10 道高难真题与 4 道封存留出题实测报告](reports/03-复杂与对抗场景实测与全量回归报告.md)
- [全部 Bug 与架构去侵入完整台账](reports/01-全部Bug与设计问题完整清单.md)
- [三轮跨模型对抗辩论与 `/reflect` 深度复盘记录](reports/04-三轮跨模型辩论与Reflect复盘记录.md)
- [下一轮产品与工程待办清单（10 项）](reports/reflect_backlog_20261221.md)
- [语雀可直接发布的精简终稿](reports/05-语雀可发终稿-全球诉讼与仲裁产品架构与实测汇报.md)
- [单文件离线图文交互报告（下载双击即开）](reports/Litigation-架构与高难诉讼实测报告.html)

### 2. 三层纯英文诉讼提示词全文（`prompts/`，同步自 `050cf4fb0`）

- [公共执业规范 `craft-rules.md`](prompts/craft-rules.md)（4,529 字符）
- [独立诉讼主控 `litigation-main.md`](prompts/litigation-main.md)（9,751 字符）
- [诉讼起草专家 `litigation-drafting.md`](prompts/litigation-drafting.md)（6,246 字符）
- [诉讼独立审阅 `litigation-review.md`](prompts/litigation-review.md)（7,846 字符）
- [全球法律研究 `litigation-research.md`](prompts/litigation-research.md)（6,647 字符）
- [按需技能卡片 `SKILL.md`](prompts/SKILL.md)（13,084 字符）

### 3. 核心隔离与控制杠杆源码（`code/`，同步自 `050cf4fb0`）

- Worker 侧：[诉讼档案与角色装配 `litigation-profile.ts`](code/worker/litigation-profile.ts) | [工具动态挂载 `tool-extensions.ts`](code/worker/tool-extensions.ts) | [主控保底预算 `budget-flow.ts`](code/worker/budget-flow.ts) | [客观复核回执 `verification-receipt.ts`](code/worker/verification-receipt.ts)
- Backend 侧：[在线多语种分流入口 `litigation_entry.py`](code/backend/litigation_entry.py) | [文件级保密筛查 `litigation_file_security.py`](code/backend/litigation_file_security.py)

---

## 三、待公司测试站验收的清晰边界

本次全部实测均在本地真实 MySQL 9.4.0、FastAPI 后端、Node 24 Worker 与真实大模型环境下完成。公司测试站四层语义知识库（OpenSearch、Qdrant、Neo4j）、Linux 隔离沙箱容器、线上多账号权限、SuperDoc 多人协作审阅、真实律所利益冲突数据库、企业日历推送，以及两名当地执业律师双盲终验，均安排在下一阶段在公司测试站推进。
