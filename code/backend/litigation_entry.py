"""Dispute entry classification and restriction predicates.

Separates three concerns that must not be conflated:
1. Active litigation entry (``litigationEntry == "active"``): routes Main to
   the litigation controller prompt and keeps built-in litigation skills.
2. Passive skill catalog (``mandate.skills``): never activates litigation entry
   by itself, and user-created skills named ``litigation`` never count.
3. Project file restrictions (``litigationMatterActive``): stays active when a
   Project already has a litigation ledger even if a new request is ordinary
   non-litigation work, while ordinary Projects avoid querying litigation state.

Never searches unselected Project files or inspects file bodies to classify a
request.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Optional

from ..infrastructure.db.repositories import runs
from ..infrastructure.db.repositories.litigation import SqlRevisionRepository
from . import permissions

LITIGATION_SKILL_IDS = frozenset({
    "litigation",
    "drafting/litigation-gates",
    "review/litigation-gates",
    "legal_research/litigation-gates",
})


@dataclass(frozen=True)
class EntryDecision:
    active: bool
    matter_active: bool
    skills: list[dict[str, Any]]


def is_builtin_litigation_skill(skill: Any) -> bool:
    return (
        isinstance(skill, dict)
        and skill.get("source") == "builtin"
        and skill.get("id") in LITIGATION_SKILL_IDS
    )


def _without_builtin_litigation(catalog: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [skill for skill in catalog if not is_builtin_litigation_skill(skill)]


# Restrict only authenticated user instructions, never words inside a case file.
_RECORD_ONLY = re.compile(
    r"(?:不得|严禁|禁止|不要|不许|不可|不|勿)(?:再|允许|进行|使用|做)?(?:联网(?:检索|搜索|查找)?|外搜|上网|查(?:阅)?外部(?:资料|法律|来源)|外部(?:检索|搜索|研究))"
    r"|(?:只|仅)(?:可|能|限)?(?:使用|根据|依据|基于|依照|看|按|用)(?:当轮|本轮|已|当前|本次|所|随附|收到|提供|给定|有|的|附|及|上传|现){0,8}(?:卷内|案卷|卷宗|材料|附件)"
    r"|(?:不要|不得|禁止|严禁)(?:对外)?(?:发送|提交|递交)(?:、(?:发送|提交|递交))?(?:或|、|和)联网检索"
    r"|\b(?:closed[- ]record|(?:use|rely on|work (?:from|with)) only (?:the )?(?:supplied|provided|attached|enclosed) (?:record|materials|files|documents|authorities))\b"
    r"|\b(?:do not|don['’]t|must not|no|never) (?:use |conduct |perform )?(?:(?:outside|external|online|internet|web) (?:research|search(?:es)?|sources?)|(?:search|look) (?:outside|online|the web))\b",
    re.I,
)

# Transactional contract-clause mentions (e.g. "仲裁条款", "索赔条款", "arbitration clause")
# must not hijack contract translation, drafting, or review into litigation mode.
_ZH_CLAUSE_HEAD = (
    r"(?:无)?(?:仲裁(?:协议|地|程序)?|诉讼(?:管辖)?|争议解决|纠纷解决|管辖(?:权)?|"
    r"适用法|准据法|索赔(?:上限|期限|限制|条件)?|违约(?:金|责任)?|免责|责任限制|赔偿|抗辩)"
)
_ZH_CLAUSE_JOIN = r"(?:与|及|和|或|、|\/|以及)?"
_ZH_CLAUSE_TAIL = r"(?:条款|约定|条文|章节|部分|安排|机制|声明|保证|陈述|承诺|条件|披露(?:清单|附表|表)?)"
_ZH_CLAUSE_MENTION = re.compile(rf"{_ZH_CLAUSE_HEAD}(?:{_ZH_CLAUSE_JOIN}{_ZH_CLAUSE_HEAD})*{_ZH_CLAUSE_TAIL}")
_ZH_PAREN_CLAUSE_TITLE = re.compile(
    rf"第[0-9一二三四五六七八九十百零两.\-]+(?:条|款|章|节|项)\s*[（(]\s*"
    rf"{_ZH_CLAUSE_HEAD}(?:{_ZH_CLAUSE_JOIN}{_ZH_CLAUSE_HEAD})*\s*[）)]"
)
_ZH_CONTRACT_ARB_AGREEMENT = re.compile(
    r"(?:合同|协议|保函|SPA|MSA|NDA)[^，。；！？\n]{0,6}(?:中|里|内)的?仲裁协议(?!(?:是否)?无效|效力(?:异议|争议|认定))"
    r"|(?:翻译|审阅|审查|修改|起草|草拟|拟定|对比|比较|解释)[^，。；！？\n]{0,18}仲裁协议(?!(?:是否)?无效|效力(?:异议|争议|认定))",
    re.I,
)

_EN_CLAUSE_HEAD = (
    r"(?:no[- ]?)?"
    r"(?:litigation|arbitration|dispute[- ]resolution|forum[- ]selection|jurisdiction|"
    r"governing[- ]law|choice[- ]of[- ]law|claims?|indemnit(?:y|ies)|limitation\s+of\s+liability|"
    r"liability|warranty|warranties|liquidated\s+damages)"
)
_EN_CLAUSE_JOIN = r"(?:\s*(?:,|/|&|\band\b|\bor\b)\s*)"
_EN_CLAUSE_TAIL = (
    r"(?:clauses?|provisions?|sections?|articles?|language|terms?|wording|exposure|risks?|"
    r"representations?|warranties|reps?(?:\s*(?:and|&)\s*warranties)?|covenants?|"
    r"disclosures?|schedules?|carve[- ]?outs?|caps?|limitations?)"
)
_EN_CLAUSE_MENTION = re.compile(
    rf"\b{_EN_CLAUSE_HEAD}(?:{_EN_CLAUSE_JOIN}{_EN_CLAUSE_HEAD})*\s+{_EN_CLAUSE_TAIL}\b"
    rf"|\b(?:clauses?|provisions?|sections?|articles?|terms?|representations?|warranties|disclosures?|schedules?)"
    rf"\s+(?:on|regarding|concerning|governing|for|of|relating\s+to)\s+"
    rf"{_EN_CLAUSE_HEAD}(?:{_EN_CLAUSE_JOIN}{_EN_CLAUSE_HEAD})*\b",
    re.I,
)
_EN_PAREN_CLAUSE_TITLE = re.compile(
    rf"\b(?:sections?|articles?|clauses?|paragraphs?|schedules?)\s+[0-9A-Za-z.\-]+\s*"
    rf"\(\s*{_EN_CLAUSE_HEAD}(?:{_EN_CLAUSE_JOIN}{_EN_CLAUSE_HEAD})*\s*\)",
    re.I,
)
_EN_CONTRACT_ARB_AGREEMENT = re.compile(
    r"(?<!challenge\s)(?<!challenges\s)(?<!enforce\s)(?<!enforcing\s)(?<!compel\s)(?<!invalidate\s)"
    r"\b(?:arbitration|dispute[- ]resolution|forum[- ]selection|jurisdiction)\s+agreements?\b"
    r"(?!\s+(?:is|are|was|were)\s+(?:invalid|void|unenforceable|pathological))",
    re.I,
)

_DISPUTE_REQUEST = re.compile(
    # Chinese formal & natural dispute engagement (including Beacon T01 natural wording).
    r"诉讼|起诉|应诉|仲裁|庭审|听证(?:会)?(?:书面意见|陈述|答辩|意见书|资料|材料)|开庭|庭前|答辩|举证|质证|取证|诉状|反诉|上诉|再审|"
    r"原告|被告|简易判决|管辖权异议|执行异议|证据意见|反对意见|代理词|辩护词|抗辩|诉前|"
    r"财产保全|诉讼保全|裁决书|判决书|裁定书|案卷|卷宗|索赔|诉讼时效|催款(?:律师)?函|律师函|(?:法院的?|开庭|民事)传票|"
    r"(?:排除证据|简易判决|审前|撤诉|驳回|法院)动议|"
    r"内部判断不要带进对外稿|不要把内部.{0,8}带进对外|替我们争什么|哪里可能输|沿用卷内编号|"
    r"接手办理(?:这个|该)?案子|接手(?:这个|该)?案件|催托管人.{0,8}(?:放款|放钱)|"
    # English formal & natural dispute engagement (including Z01 T01 natural wording).
    r"litigat|arbitrat|pleading|lawsuit|complaint|trial brief|court filing|proof.gap|"
    r"\b(?:(?:court|writ\s+of|originating|civil)\s+summons|(?:served\s+with|received)\s+(?:a|the)\s+(?:(?:writ\s+of|originating|court)\s+)?summons)\b|"
    r"\b(?:plaintiff|defendant|counterclaim|cross-?claim|summary\s+judgment|"
    r"opposing\s+counsel|threaten(?:ing|ed|s)?\s+to\s+sue|opposing\s+side\s+produced|"
    r"cross-?examination|reply\s+submission|rejoinder|"
    r"(?:the\s+)?tribunal['’]?s\s+procedural\s+order|procedural\s+order\s+(?:no\.?|number|#)\s*\d+|"
    r"submission\s+to\s+(?:the\s+)?tribunal|"
    r"(?:claimant|respondent)['’]?s\s+(?:claim|statement|submission|brief|pleading|notice|demand|evidence|exhibit|witness|expert|case)|"
    r"(?:exhibit|evidence)\s+produced\s+by|"
    r"motion\s+(?:to\s+(?:dismiss|compel|strike|stay|quash)|for\s+summary\s+judgment|in\s+limine)|"
    r"opposition\s+(?:brief|to\s+summary\s+judgment|to\s+motion)|deposition|subpoena|"
    r"interrogator(?:y|ies)|privilege\s+log|statement\s+of\s+(?:claim|defen[cs]e)|"
    r"(?:enforc(?:e|ing)|(?:recognition\s+and\s+)?enforcement\s+of)\s+(?:(?:the|an?|this|foreign|final|domestic|arbitral)\s+){0,3}awards?|"
    r"award\s+enforcement|letter\s+of\s+demand|demand\s+letter|"
    r"notice\s+of\s+arbitration|pre-action\s+(?:letter|protocol)|statute\s+of\s+limitations|"
    r"limitation\s+period|evidentiary\s+(?:objection|hearing|memo|opinion)|"
    r"(?:chronology|timeline)(?=[\s\S]{0,160}\b\w+\s+v(?:s)?\.?\s+\w+\b|[\s\S]{0,500}\bin\s+court\b)|"
    r"docket\s+(?:entry|number|no\.?)|case\s+no\.?|civil\s+action|"
    r"duty\s+judge|dispute\s+out\s+of\s+(?:the\s+)?(?:local\s+)?court|addressed\s+to\s+the\s+court|"
    r"other\s+side['’]?s\s+(?:best\s+)?points|disputed\s+facts\s+and\s+(?:the\s+)?authorities)\b|"
    # German dispute proceedings
    r"\b(?:klageschrift|schiedsklage|mahnschreiben|klageerwiderung|berufungsschrift|"
    r"einstweilige\s+verf[üu]gung|kl[äa]ger(?:in)?|beklagte[rn]?|landgericht|oberlandesgericht|schiedsgericht)\b|"
    # French dispute proceedings
    r"\b(?:assignation|mise\s+en\s+demeure|requ[êe]te\s+d['’]arbitrage|m[ée]moire\s+en\s+(?:demande|d[ée]fense)|"
    r"tribunal\s+(?:judiciaire|de\s+commerce|arbitral)|cour\s+d['’]appel|demandeur|d[ée]fendeur)\b|"
    # Japanese dispute proceedings
    r"訴状|答弁書|準備書面|仮処分|申立書|催告書|仲裁申立|仲裁判断|地方裁判所|高等裁判所|控訴状|"
    # Spanish dispute proceedings
    r"\b(?:demanda\s+judicial|demanda\s+arbitral|contestaci[óo]n\s+a\s+la\s+demanda|"
    r"requerimiento\s+de\s+pago|notificaci[óo]n\s+de\s+arbitraje|laudo\s+arbitral|"
    r"demandante|demandado|juzgado)\b",
    re.I,
)

# Concrete active proceeding / live dispute markers that prevent a request from being treated as pre-signing contract work.
_ACTIVE_PROCEEDING = re.compile(
    r"已经(?:发来|提交|提起|启动|发起|立案).{0,10}(?:仲裁|诉讼|起诉|反诉|律师函|催款|传票)|"
    r"(?:提交|提起|发起|启动|申请).{0,6}(?:仲裁申请|仲裁|诉讼|起诉|反诉|财产保全|诉讼保全)|"
    r"(?:仲裁|诉讼|争议|纠纷)(?:案件|案|程序)|"
    r"收到.{0,8}(?:传票|仲裁通知|裁决书|判决书|起诉状|律师函|催款函)|"
    r"(?:起草|准备|撰写|拟定).{0,10}(?:仲裁答复|答辩状|起诉状|反诉状|仲裁申请|上诉状|催款(?:律师)?函|律师函)|"
    r"(?:法院的?|开庭|民事)传票|应诉|开庭|庭审|立案|执行异议|管辖权异议|"
    r"内部底线|和解底线|"
    r"\b(?:served\s+with|received\s+(?:a|the))\s+(?:(?:writ\s+of|originating|court)\s+)?summons\b|"
    r"\b(?:court|writ\s+of|originating|civil)\s+summons\b|"
    r"\b(?:already\s+filed|commenced\s+(?:arbitration|litigation|proceedings?)|"
    r"filed\s+(?:a|the)\s+(?:claim|complaint|lawsuit|arbitration|request\s+for\s+arbitration)|"
    r"(?:pending|ongoing|active)\s+(?:arbitration|litigation|dispute|lawsuit|proceeding)|"
    r"arbitration\s+(?:case|matter|proceeding|claim)|litigation\s+(?:case|matter|proceeding)|"
    r"notice\s+of\s+arbitration|request\s+for\s+arbitration|statement\s+of\s+(?:claim|defen[cs]e)|"
    r"response\s+to\s+(?:the\s+)?notice\s+of\s+arbitration|"
    r"draft\s+(?:an?\s+)?(?:answer|defen[cs]e|reply|pleading|complaint|demand\s+letter|letter\s+of\s+demand)|"
    r"klageschrift|assignation|demanda\s+judicial)\b|訴状|答弁書",
    re.I,
)

_AMBIGUOUS_WORK_PRODUCT = re.compile(
    r"\b(?:chronology|timeline|memo(?:randum)?|case assessment)\b|时间线|大事记|案情分析|备忘录",
    re.I,
)

_DISPUTE_DOCUMENT = re.compile(
    r"\b(?:letter of demand|demand letter|notice of arbitration|writ of summons|originating summons|court summons|"
    r"arbitral award|statement of claim|klageschrift|assignation|demanda judicial)\b|"
    r"催款(?:律师)?函|律师函|仲裁通知书|法院传票|仲裁裁决书|起诉状|民事起诉状|民事判决书|訴状",
    re.I,
)

# Unambiguous procedural court/arbitration filing filenames safe for neutral first-turn intake
# ONLY when explicitly attached in `files` or `upload_refs` (never unselected project files).
_STRONG_PROCEDURAL_DOCUMENT = re.compile(
    r"\b(?:notice of arbitration|writ of summons|originating summons|court summons|arbitral award|"
    r"statement of claim|statement of defen[cs]e|klageschrift|schiedsklage|assignation|demanda judicial)\b|"
    r"仲裁通知书|法院传票|仲裁裁决书|民事起诉状|起诉状|仲裁申请书|民事判决书|訴状|答弁書",
    re.I,
)

_TRANSLATION_TASK = re.compile(r"翻译|译成|译为|中译英|英译中|\btranslat(?:e|ing|ion)\b", re.I)

_SUBSTANTIVE_DISPUTE_WORK_WITH_TRANSLATION = re.compile(
    r"(?:起草|撰写|准备|拟定|分析|出具).{0,10}(?:仲裁答复|答辩|起诉状|反诉|代理词|律师函|应诉|抗辩|管辖权异议|诉讼策略)"
    r"|\b(?:draft|prepare|file|analyse|analyze)\s+(?:an?\s+|the\s+)?(?:response|answer|defen[cs]e|pleading|complaint|counterclaim|strategy|submission)\b",
    re.I,
)

_CASE_EVIDENCE_REF = re.compile(
    r"证据|证物|案卷|卷宗|证词|证人|庭审|仲裁庭|\b(?:exhibit|evidence|deposition|witness\s+statement|record)\b",
    re.I,
)

_NON_LITIGATION_INSTRUMENT = re.compile(
    r"保密协议|商业合同|买卖合同|销售合同|采购合同|服务协议|服务合同|劳动合同|雇佣合同|租赁合同|顾问协议|"
    r"股权收购协议|股权转让协议|并购协议|投资协议|股东协议|合资协议|独立保函|银行保函|履约保函|保函|"
    r"隐私政策|董事会纪要|董事会决议|股东会决议|招股书|产品说明书|"
    r"\b(?:nda|spa|msa|sha|sla|non-disclosure\s+agreement|confidentiality\s+agreement|"
    r"commercial\s+contract|sales\s+contract|purchase\s+agreement|share\s+purchase\s+agreement|"
    r"master\s+services?\s+agreement|service\s+agreement|vendor\s+agreement|supply\s+agreement|"
    r"employment\s+agreement|consulting\s+agreement|lease\s+agreement|guarantee|performance\s+bond|"
    r"letter\s+of\s+credit|privacy\s+policy|board\s+minutes|board\s+resolution|prospectus|term\s+sheet)\b",
    re.I,
)

_TRANSACTIONAL_VERB = re.compile(
    r"审阅|审查|审核|审一下|看看|核对|修改|起草|草拟|拟定|设计条款|对比|比较|总结|解释|标出|"
    r"\b(?:review|redline|draft|revise|amend|negotiat(?:e|ing)|compare|summariz(?:e|ing)|explain|check)\b",
    re.I,
)

_PREVENT_FUTURE_DISPUTE = re.compile(
    r"(?:避免|防止|预防|规避).{0,12}(?:将来|未来|日后|后续)?(?:发生)?(?:仲裁|诉讼|争议|纠纷)"
    r"|(?:看|评估|分析).{0,12}(?:争议|纠纷)?去法院诉讼的风险"
    r"|\b(?:avoid|prevent|mitigate)\s+(?:future\s+)?(?:litigation|arbitration|disputes?)\b"
    r"|\b(?:indemnity\s+and\s+litigation\s+exposure|litigation\s+exposure)\b",
    re.I,
)

_NEW_COMMERCIAL_CONTRACT = re.compile(
    r"(?:起草|审阅|审查|审核|修改|翻译|对比|看看).{0,20}(?:新(?:的|签)?|另(?:一份)?).{0,12}(?:合同|协议)"
    r"|\b(?:draft|review|revise|translate|compare)\s+(?:a|this|the)\s+new\s+(?:contract|agreement)\b",
    re.I,
)

_CONTINUATION_REQUEST = re.compile(
    r"继续|接着|续办|沿用|原任务|上次|刚才|补件|补充材料|更新台账|更新草稿|下一步|"
    r"\b(?:continue|resume|proceed|follow[- ]?up|next\s+step|pick\s+up\s+where)\b",
    re.I,
)

# Instructions that operate on an existing litigation matter (case handoff, hearing/case memory,
# or matter ledger intake) without hijacking unrelated afternoon non-litigation work.
_ACTIVE_MATTER_INSTRUCTION = re.compile(
    r"本案|这个案子|该案(?!例)|办案习惯|第一批材料|入卷|(?:诉讼|案件|证据|事实)台账|"
    r"(?:请)?(?:记住|记一下|记录).{0,24}(?:听证|证据|庭审|案卷|卷宗|本案|和解|底线)|"
    r"(?:听证|庭审|仲裁庭).{0,20}(?:证人|访谈|提纲|资料|材料)|"
    r"(?:证人|访谈|提纲).{0,20}(?:听证|庭审|仲裁庭)|"
    r"^\s*(?:请先?|先)?(?:读取|查看|拉取|同步).{0,16}项目记忆.{0,16}[。！!]?\s*$|"
    r"(?:读取|查看|拉取|同步).{0,12}项目记忆.{0,24}(?:本案|听证|庭审|案卷|诉讼|仲裁|办案)|"
    r"\b(?:matter\s+memory|case\s+memory)\b|"
    r"\bwitness\s+(?:interview|outline|statement|prep)\b[\s\S]{0,60}\b(?:hearing|trial|tribunal|arbitration|court)\b|"
    r"\b(?:hearing|trial|tribunal|arbitration|court)\b[\s\S]{0,60}\bwitness\s+(?:interview|outline|statement|prep)\b",
    re.I,
)

# Dispute casework indicators that must NEVER be misclassified as a non-litigation contract review,
# even when the underlying document being examined is a sales contract, MSA, or NDA exhibit.
_DISPUTE_CONTEXT_WORK = re.compile(
    r"抗辩|答辩|反驳|质证|举证|补充证据|作为证据|证据|证物|案卷|卷宗|时间线|大事记|"
    r"原告|被告|申请人|被申请人|仲裁庭|合议庭|对方(?:刚|提交|交上来|主张|指控)|"
    r"\b(?:defen[cs]e|exhibit|evidence|plaintiff|defendant|"
    r"chronology|produced\s+by|opposing\s+counsel|counterclaim|rebuttal)\b",
    re.I,
)

# Controlled post-read escalation signals (must hit >= 2 distinct hard procedural categories
# and must not be a draft/template commercial agreement).
_ESCALATION_SIGNALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "court_or_tribunal_heading",
        re.compile(
            r"\b(?:in\s+the\s+(?:high|supreme|district|circuit|commercial|federal)\s+court|"
            r"united\s+states\s+district\s+court|international\s+court\s+of\s+arbitration|"
            r"siac|hkiac|lcia|icc\s+international\s+court|cietac|"
            r"landgericht|oberlandesgericht|tribunal\s+(?:judiciaire|de\s+commerce|arbitral)|juzgado)\b"
            r"|中华人民共和国.{0,16}人民法院|(?:高级|中级|基层|海事|金融|知识产权)人民法院|仲裁委员会|地方裁判所",
            re.I,
        ),
    ),
    (
        "case_or_docket_number",
        re.compile(
            r"\b(?:case\s+no\.?|docket\s+no\.?|arbitration\s+no\.?|claim\s+no\.?|arb/\d{2,6}|az\.?\s*\d)\s*[:#]?\s*[A-Za-z0-9\-/]+"
            r"|[（(]20\d{2}[）)].{1,10}(?:民初|民终|执|裁|仲)\d+号|案号\s*[:：]\s*\S+",
            re.I,
        ),
    ),
    (
        "procedural_caption_or_filing",
        re.compile(
            r"\b(?:notice\s+of\s+arbitration|statement\s+of\s+(?:claim|defen[cs]e)|writ\s+of\s+summons|"
            r"originating\s+summons|civil\s+complaint|klageschrift|assignation|demanda\s+judicial|"
            r"(?:claimant|plaintiff)\s*[:\n].{0,120}(?:respondent|defendant))\b"
            r"|民事起诉状|仲裁申请书|应诉通知书|开庭传票|原告\s*[:：].{0,120}被告\s*[:：]|申请人\s*[:：].{0,120}被申请人\s*[:：]|訴状",
            re.I | re.S,
        ),
    ),
    (
        "service_or_hearing_deadline",
        re.compile(
            r"\b(?:response\s+to\s+(?:the\s+)?notice\s+of\s+arbitration|answer\s+(?:is\s+)?due|"
            r"within\s+\d+\s+(?:calendar\s+|business\s+)?days\s+(?:of|after|from)\s+(?:service|receipt)|"
            r"hearing\s+date|return\s+date|date\s+of\s+service)\b"
            r"|举证期限|答辩期|开庭时间|开庭日期|送达回证|收到本(?:通知书|传票|起诉状)之日起\d+日内",
            re.I,
        ),
    ),
)

_COMMERCIAL_TEMPLATE_HEADING = re.compile(
    r"\b(?:non-disclosure\s+agreement|confidentiality\s+agreement|share\s+purchase\s+agreement|"
    r"master\s+services?\s+agreement|mutual\s+nda|sales\s+contract)\b"
    r"|保密协议|股权转让协议|买卖合同|销售合同|服务协议",
    re.I,
)


def detect_litigation_escalation_signals(text: str, filename: str = "") -> list[str]:
    """Return distinct hard procedural signal categories found in a read document.

    Pure commercial contracts (NDA/SPA/MSA) are excluded unless at least three
    hard procedural signals including a court/tribunal heading and docket number
    are present (e.g. a contract exhibit attached to a live court filing).
    """
    sample = f"{filename or ''}\n{(text or '')[:16000]}"
    hits = [name for name, pattern in _ESCALATION_SIGNALS if pattern.search(sample)]
    if _COMMERCIAL_TEMPLATE_HEADING.search(sample):
        if len(hits) < 3 or not {"court_or_tribunal_heading", "case_or_docket_number"} <= set(hits):
            return []
    return hits


def can_escalate_to_litigation(text: str, filename: str = "") -> bool:
    """Controlled escalation gate: requires >= 2 distinct hard procedural signals."""
    return len(detect_litigation_escalation_signals(text, filename)) >= 2


def mask_transactional_clause_mentions(text: str) -> str:
    masked = _ZH_PAREN_CLAUSE_TITLE.sub(" ", text or "")
    masked = _ZH_CLAUSE_MENTION.sub(" ", masked)
    masked = _ZH_CONTRACT_ARB_AGREEMENT.sub(" ", masked)
    masked = _EN_PAREN_CLAUSE_TITLE.sub(" ", masked)
    masked = _EN_CLAUSE_MENTION.sub(" ", masked)
    return _EN_CONTRACT_ARB_AGREEMENT.sub(" ", masked)


def _dispute_document(name: str) -> bool:
    return bool(_DISPUTE_DOCUMENT.search(re.sub(r"[-_]+", " ", name or "")))


def _strong_procedural_document(name: str) -> bool:
    return bool(_STRONG_PROCEDURAL_DOCUMENT.search(re.sub(r"[-_]+", " ", name or "")))


def is_dispute_request(
    request_text: str,
    *,
    files: Iterable[dict[str, Any]] = (),
    upload_refs: Iterable[dict[str, Any]] = (),
) -> bool:
    cleaned = mask_transactional_clause_mentions(request_text or "")
    if _DISPUTE_REQUEST.search(cleaned):
        return True
    attached = (*files, *upload_refs)
    if any(_strong_procedural_document(str(ref.get("name") or "")) for ref in attached):
        return True
    if _AMBIGUOUS_WORK_PRODUCT.search(cleaned):
        return any(_dispute_document(str(ref.get("name") or "")) for ref in attached)
    return False


def _is_explicit_non_litigation_switch(
    raw_text: str,
    cleaned_text: str,
    *,
    continuing_session: bool = False,
) -> bool:
    """True when the user is clearly requesting standalone translation or pre-signing commercial contract work.

    Runs BEFORE dispute keyword matching and active-matter continuation so that:
    - Translating a notice, award, judgment, demand letter, or NDA stays non-litigation
      (unless continuing case-evidence translation inside an active litigation session
      or combining translation with drafting an operative dispute filing).
    - Reviewing/drafting a commercial contract/NDA/SPA/guarantee (even mentioning avoiding
      future arbitration or indemnity/claim clauses) stays non-litigation when no live
      dispute proceeding is invoked.
    - Checking contract clauses inside an ongoing litigation session (e.g.
      "继续核对合同里的仲裁条款有没有瑕疵") stays in litigation.
    """
    raw = raw_text or ""
    if _TRANSLATION_TASK.search(raw):
        if _SUBSTANTIVE_DISPUTE_WORK_WITH_TRANSLATION.search(raw):
            return False
        if (
            continuing_session
            and _CONTINUATION_REQUEST.search(raw)
            and _CASE_EVIDENCE_REF.search(raw)
            and not _NON_LITIGATION_INSTRUMENT.search(raw)
            and not _NEW_COMMERCIAL_CONTRACT.search(raw)
        ):
            return False
        return True

    if _ACTIVE_PROCEEDING.search(raw) or _DISPUTE_CONTEXT_WORK.search(raw):
        return False

    if _NEW_COMMERCIAL_CONTRACT.search(raw):
        return True

    if continuing_session:
        # In an ongoing litigation session, checking underlying contract clauses or continuing
        # review stays in litigation unless the user explicitly switches to a new commercial
        # transaction (handled above) or asks to prevent future disputes without continuing words.
        if not _CONTINUATION_REQUEST.search(raw) and _PREVENT_FUTURE_DISPUTE.search(raw) and _TRANSACTIONAL_VERB.search(raw):
            return True
        return False

    if _NON_LITIGATION_INSTRUMENT.search(raw) and (
        _TRANSACTIONAL_VERB.search(raw) or _PREVENT_FUTURE_DISPUTE.search(raw)
    ):
        return True

    if _PREVENT_FUTURE_DISPUTE.search(raw) and _TRANSACTIONAL_VERB.search(raw):
        return True

    return False


def _project_has_active_matter(db: Any, project_id: str) -> bool:
    if db is not None and not hasattr(db, "execute"):
        return False
    return bool(permissions.litigation(db).active(project_id))


def _session_latest_in_litigation(db: Any, session_id: Optional[str], uid: str, project_id: str) -> bool:
    """True when the most recent root Run of this session on ``project_id`` was in litigation.

    A first request can fail before the ledger's first write, so follow-up turns
    in the same session keep litigation entry unless the user switches to an
    explicit non-litigation task.
    """
    if not session_id or db is None or not hasattr(db, "execute"):
        return False
    same_project = [
        mandate
        for mandate in runs.root_mandates(db, session_id, uid)
        if mandate.get("projectId") == project_id
    ]
    if not same_project:
        return False
    return is_litigation_run(same_project[-1])


def select_entry(
    db: Any,
    catalog: list[dict[str, Any]],
    *,
    project_id: Optional[str],
    session_id: Optional[str],
    uid: str,
    litigation: Optional[dict[str, Any]],
    selected_skills: list[dict[str, Any]],
    request_text: str,
    files: list[dict[str, Any]],
    upload_refs: list[dict[str, Any]],
) -> EntryDecision:
    if litigation is not None:
        active_matter = bool(project_id and _project_has_active_matter(db, project_id))
        return EntryDecision(active=True, matter_active=active_matter, skills=list(catalog))
    if any(is_builtin_litigation_skill(skill) for skill in selected_skills):
        active_matter = bool(project_id and _project_has_active_matter(db, project_id))
        return EntryDecision(active=True, matter_active=active_matter, skills=list(catalog))
    if not project_id:
        return EntryDecision(active=False, matter_active=False, skills=_without_builtin_litigation(catalog))

    # Project file protection is independent of the skill catalog: check the
    # ledger even when catalog has no built-in litigation skill so Zone 4/5
    # restricted files stay protected across file_read and knowledge_search.
    active_matter = _project_has_active_matter(db, project_id)
    if not any(is_builtin_litigation_skill(skill) for skill in catalog):
        return EntryDecision(active=False, matter_active=active_matter, skills=list(catalog))

    continuing_session = _session_latest_in_litigation(db, session_id, uid, project_id)

    raw_text = request_text or ""
    cleaned_text = mask_transactional_clause_mentions(raw_text)

    if _is_explicit_non_litigation_switch(raw_text, cleaned_text, continuing_session=continuing_session):
        return EntryDecision(
            active=False,
            matter_active=active_matter,
            skills=_without_builtin_litigation(catalog),
        )

    if continuing_session:
        return EntryDecision(active=True, matter_active=active_matter, skills=list(catalog))

    if active_matter and (
        _CONTINUATION_REQUEST.search(cleaned_text) or _ACTIVE_MATTER_INSTRUCTION.search(cleaned_text)
    ):
        return EntryDecision(active=True, matter_active=active_matter, skills=list(catalog))

    if is_dispute_request(raw_text, files=files, upload_refs=upload_refs):
        return EntryDecision(active=True, matter_active=active_matter, skills=list(catalog))

    return EntryDecision(
        active=False,
        matter_active=active_matter,
        skills=_without_builtin_litigation(catalog),
    )


def enabled(mandate: dict[str, Any] | None) -> bool:
    """True when the Mandate activates litigation entry (never triggered by passive ``mandate.skills``)."""
    if not isinstance(mandate, dict):
        return False
    if mandate.get("litigation") is not None or mandate.get("litigationEntry") == "active":
        return True
    return any(is_builtin_litigation_skill(skill) for skill in (mandate.get("selectedSkills") or ()))


def is_litigation_run(mandate: dict[str, Any] | None) -> bool:
    """Cross-slice contract: True only when this Run is genuinely a litigation task.

    - Active litigation runs (``litigationEntry == "active"``, non-None ``litigation`` scope,
      or built-in ``litigation`` in ``selectedSkills``) return True.
    - Pure non-litigation runs in a mixed Project (``litigationEntry`` absent/inactive and
      no ``litigation`` scope, even when ``litigationMatterActive`` is True) return False.
    - Legacy direct ``compose()`` test Mandates that omit ``litigationEntry`` while carrying
      built-in ``litigation`` in ``skills`` (together with ``litigation_decision`` or no
      explicit ``allowedActions``) remain compatible, while a passive catalog injected onto
      an ordinary run without ``litigation_decision`` returns False.
    """
    if not isinstance(mandate, dict):
        return False
    if mandate.get("litigation") is not None:
        return True
    entry = mandate.get("litigationEntry")
    if entry is not None:
        return entry == "active"
    if any(is_builtin_litigation_skill(skill) for skill in (mandate.get("selectedSkills") or ())):
        return True
    if mandate.get("litigationMatterActive"):
        return False
    if any(is_builtin_litigation_skill(skill) for skill in (mandate.get("skills") or ())):
        actions = mandate.get("allowedActions")
        if actions is None or "litigation_decision" in actions:
            return True
    return False


def needs_file_restrictions(mandate: dict[str, Any] | None) -> bool:
    """Cross-slice contract: True whenever Zone 4/5 or restricted-file protections apply."""
    if not isinstance(mandate, dict):
        return False
    if is_litigation_run(mandate):
        return True
    if bool(mandate.get("litigationMatterActive")):
        return True
    lit = mandate.get("litigation")
    if isinstance(lit, dict) and bool(lit.get("privilegedObjects")):
        return True
    for rule in mandate.get("access") or ():
        if (
            isinstance(rule, dict)
            and rule.get("mode") == "deny"
            and isinstance(rule.get("object"), dict)
            and rule["object"].get("kind") == "file"
        ):
            return True
    return False


def session_is_litigation(db: Any, session_id: Optional[str], project_id: Optional[str]) -> bool:
    """Session-level litigation check decoupled from Project-wide ledger presence.

    - Ordinary projects with no litigation ledger return False.
    - In a project with a litigation ledger, a session with NO recorded runs
      fails closed (True) so legacy/closed litigation sessions remain private.
    - A session with runs returns True iff at least one run is a litigation run;
      a session whose runs are exclusively non-litigation returns False so
      afternoon non-litigation work can be shared or detached normally.
    """
    if not project_id or db is None or not hasattr(db, "execute"):
        return False
    if not SqlRevisionRepository(db).exists(project_id):
        return False
    if not session_id:
        return True
    session_runs = runs.for_session(db, session_id)
    if not session_runs:
        return True
    return any(is_litigation_run(run.get("mandate")) for run in session_runs)


def restrict_record_only(mandate: dict[str, Any], request_text: str) -> None:
    if mandate.get("projectId") and enabled(mandate) and _RECORD_ONLY.search(request_text or ""):
        mandate["allowedActions"] = [
            action for action in mandate["allowedActions"] if action not in {"web_search", "web_read"}
        ]


def apply_entry(mandate: dict[str, Any], decision: EntryDecision, *, request_text: str) -> None:
    if decision.active:
        mandate["litigationEntry"] = "active"
    if decision.matter_active:
        mandate["litigationMatterActive"] = True
    restrict_record_only(mandate, request_text)
