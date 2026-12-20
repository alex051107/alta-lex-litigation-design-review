"""Global multi-jurisdiction cross-border transfer review and download gate."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from pydantic import AwareDatetime

from ...base import Audience, Id, LedgerInvariantError, Record


ISSUE = "CN_DATA_TRANSFER_REVIEW_REQUIRED"
GENERIC_ISSUE = "CROSS_BORDER_DATA_TRANSFER_REVIEW_REQUIRED"

_COUNTRIES = {"CN", "CHN", "PRC", "CHINA", "MAINLAND CHINA", "中国", "中国内地", "中国大陆", "中国境内"}
_EEA_CODES = frozenset({
    "EU", "EEA", "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
    "HU", "IS", "IE", "IT", "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO",
    "SK", "SI", "ES", "SE",
})
_EU_ADEQUATE = frozenset({"EU", "EEA", "GB", "CH", "JP", "KR", "NZ", "CA", "IL", "UY", "AR", "AD", "FO", "GG", "JE", "IM"})
_UK_ADEQUATE = _EEA_CODES | _EU_ADEQUATE

_JURISDICTION_ALIASES: dict[str, str] = {
    "CN": "CN", "CHN": "CN", "PRC": "CN", "CHINA": "CN", "MAINLAND CHINA": "CN",
    "中国": "CN", "中国内地": "CN", "中国大陆": "CN", "中国境内": "CN",
    "EU": "EU", "EEA": "EU", "EUROPEAN UNION": "EU", "欧盟": "EU", "欧洲经济区": "EU",
    "DE": "DE", "GERMANY": "DE", "DEUTSCHLAND": "DE", "德国": "DE",
    "FR": "FR", "FRANCE": "FR", "法国": "FR",
    "NL": "NL", "NETHERLANDS": "NL", "荷兰": "NL",
    "IE": "IE", "IRELAND": "IE", "爱尔兰": "IE",
    "ES": "ES", "SPAIN": "ES", "西班牙": "ES",
    "IT": "IT", "ITALY": "IT", "意大利": "IT",
    "GB": "GB", "UK": "GB", "UNITED KINGDOM": "GB", "ENGLAND": "GB", "WALES": "GB", "SCOTLAND": "GB", "英国": "GB",
    "SG": "SG", "SINGAPORE": "SG", "新加坡": "SG",
    "HK": "HK", "HONG KONG": "HK", "HKSAR": "HK", "香港": "HK",
    "US": "US", "USA": "US", "UNITED STATES": "US", "美国": "US",
    "CH": "CH", "SWITZERLAND": "CH", "瑞士": "CH",
    "TZ": "TZ", "TANZANIA": "TZ", "坦桑尼亚": "TZ",
    "AE": "AE", "UAE": "AE", "阿联酋": "AE",
    "JP": "JP", "JAPAN": "JP", "日本": "JP",
    "KR": "KR", "KOREA": "KR", "SOUTH KOREA": "KR", "韩国": "KR",
    "AU": "AU", "AUSTRALIA": "AU", "澳大利亚": "AU",
    "CA": "CA", "CANADA": "CA", "加拿大": "CA",
    "RU": "RU", "RUSSIA": "RU", "俄罗斯": "RU",
    "MO": "MO", "MACAU": "MO", "澳门": "MO",
    "TW": "TW", "TAIWAN": "TW", "台湾": "TW",
}


@dataclass(frozen=True)
class TransferRegimeProfile:
    code: str
    regime: str
    issue_code: str
    regulated_categories: frozenset[str]
    require_regulated_data: bool = True
    adequacy_set: frozenset[str] = frozenset()


_ALL_REGULATED = frozenset({"personal_data", "sensitive_personal", "important_data", "state_secret", "export_controlled"})

REGIME_PROFILES: dict[str, TransferRegimeProfile] = {
    "CN": TransferRegimeProfile(
        code="CN",
        regime="PRC PIPL / Data Security Law / Judicial Assistance Blocking Rules",
        issue_code=ISSUE,
        regulated_categories=_ALL_REGULATED,
        require_regulated_data=False,
    ),
    "EU": TransferRegimeProfile(
        code="EU",
        regime="EU GDPR Chapter V (Arts. 44-49)",
        issue_code=GENERIC_ISSUE,
        regulated_categories=frozenset({"personal_data", "sensitive_personal", "important_data", "export_controlled"}),
        require_regulated_data=True,
        adequacy_set=_EEA_CODES | _EU_ADEQUATE,
    ),
    "GB": TransferRegimeProfile(
        code="GB",
        regime="UK GDPR / IDTA",
        issue_code=GENERIC_ISSUE,
        regulated_categories=frozenset({"personal_data", "sensitive_personal", "important_data", "export_controlled"}),
        require_regulated_data=True,
        adequacy_set={"GB"} | _UK_ADEQUATE,
    ),
    "SG": TransferRegimeProfile(
        code="SG",
        regime="Singapore PDPA s.26 Transfer Limitation Obligation",
        issue_code=GENERIC_ISSUE,
        regulated_categories=frozenset({"personal_data", "sensitive_personal", "important_data", "export_controlled"}),
        require_regulated_data=True,
    ),
    "HK": TransferRegimeProfile(
        code="HK",
        regime="Hong Kong PDPO (DPP3 / Regulated Sector Cross-Border Guidance)",
        issue_code=GENERIC_ISSUE,
        regulated_categories=frozenset({"personal_data", "sensitive_personal", "important_data", "export_controlled"}),
        require_regulated_data=True,
    ),
    "US": TransferRegimeProfile(
        code="US",
        regime="US Export Controls (EAR/ITAR) / Regulated Privacy & Protective Restrictions",
        issue_code=GENERIC_ISSUE,
        regulated_categories=frozenset({"sensitive_personal", "state_secret", "export_controlled"}),
        require_regulated_data=True,
    ),
}

_STORAGE_CUE = r"(?:存储|储存|保存|存放|托管|保管|留存|存档|境内服务器|本地服务器|服务器|数据中心|数据存储|数据库|stored|hosted|retained|kept|located|residing|servers?|data\s+cent(?:er|re))"
_CN_LOCS = r"(?:中国境内|中国内地|中国大陆|中华人民共和国境内|上海|北京|深圳|广州|杭州|苏州|南京|成都|天津|重庆|武汉|mainland\s+china|the\s+prc|china|shanghai|beijing|shenzhen|guangzhou)"
_STORAGE = re.compile(
    rf"(?:{_STORAGE_CUE}).{{0,14}}(?:{_CN_LOCS})"
    rf"|(?:{_CN_LOCS}).{{0,14}}(?:{_STORAGE_CUE})"
    rf"|(?:中国境内|中国内地|中国大陆|上海|北京|深圳|广州|杭州|苏州|南京|成都|天津|重庆|武汉)(?:境内)?(?:服务器|数据中心|存储|保存|留存|资料|数据)",
    re.I,
)

_ORIGIN_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CN", _STORAGE),
    ("DE", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:germany|frankfurt|munich|berlin|deutschland|德国|法兰克福|慕尼黑|柏林)"
        rf"|(?:germany|frankfurt|munich|berlin|deutschland|德国|法兰克福|慕尼黑|柏林).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:german|frankfurt|munich)\s+(?:employee|hr|customer|personal|gdpr)\s+data\b"
        rf"|\b(?:personenbezogene\s+daten|mitarbeiterdaten|kundendaten|gesundheitsdaten|dsgvo)\b"
        rf"|(?:德国|法兰克福|欧盟)(?:员工|客户)?个人(?:信息|数据))",
        re.I,
    )),
    ("FR", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:france|paris|法国|巴黎)"
        rf"|(?:france|paris|法国|巴黎).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:french|paris)\s+(?:employee|hr|customer|personal|gdpr)\s+data\b"
        rf"|\b(?:donn[ée]es\s+personnelles|donn[ée]es\s+[àa]\s+caract[èe]re\s+personnel|rgpd)\b)",
        re.I,
    )),
    ("EU", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:\beu\b|\beea\b|european\s+union|欧盟|欧洲经济区)"
        rf"|(?:\beu\b|\beea\b|european\s+union|欧盟|欧洲经济区).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:eu|eea)\s+(?:gdpr|personal|employee|customer)\s+data\b|欧盟\s*gdpr)",
        re.I,
    )),
    ("GB", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:united\s+kingdom|\buk\b|london|england|wales|英国|伦敦)"
        rf"|(?:united\s+kingdom|\buk\b|london|england|wales|英国|伦敦).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:uk\s+gdpr|(?:uk|british|london)\s+(?:customer|employee|client|personal)\s+data)\b"
        rf"|(?:英国|伦敦)(?:客户|员工)?个人(?:信息|数据))",
        re.I,
    )),
    ("SG", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:singapore|新加坡)"
        rf"|(?:singapore|新加坡).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:singapore\s+(?:pdpa|personal|customer|employee)\s+data|sg\s+pdpa)\b"
        rf"|新加坡(?:客户|员工)?个人(?:信息|数据))",
        re.I,
    )),
    ("HK", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:hong\s+kong|香港)"
        rf"|(?:hong\s+kong|香港).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:hong\s+kong\s+(?:[\w-]+\s+){{0,3}}(?:pdpo|personal|customer|employee|medical|financial|regulated)\s+data|hong\s+kong\b[^.!?\n]{{0,60}}\bpdpo\b|hk\s+pdpo)\b"
        rf"|香港(?:客户|员工|医疗|金融)?个人(?:信息|数据))",
        re.I,
    )),
    ("US", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:united\s+states|\busa\b|new\s+york|california|delaware|美国|纽约)"
        rf"|(?:united\s+states|\busa\b|new\s+york|california|delaware|美国|纽约).{{0,18}}(?:{_STORAGE_CUE}))",
        re.I,
    )),
    ("TZ", re.compile(
        rf"(?:(?:{_STORAGE_CUE}).{{0,18}}(?:tanzania|dar\s+es\s+salaam|坦桑尼亚|达累斯萨拉姆)"
        rf"|(?:tanzania|dar\s+es\s+salaam|坦桑尼亚|达累斯萨拉姆).{{0,18}}(?:{_STORAGE_CUE})"
        rf"|\b(?:tanzani(?:a|an)\s+(?:pdpa|personal|customer|employee)\s+data|tz\s+pdpa)\b"
        rf"|坦桑尼亚(?:客户|员工)?个人(?:信息|数据))",
        re.I,
    )),
)

_DEST_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SG", re.compile(r"新加坡|\b(?:singapore|siac)\b", re.I)),
    ("HK", re.compile(r"香港|\b(?:hong\s+kong|hkiac)\b", re.I)),
    ("GB", re.compile(r"英国|伦敦|英格兰|\b(?:united\s+kingdom|\buk\b|london|england|wales|lcia)\b", re.I)),
    ("US", re.compile(r"美国|纽约|加州|特拉华|\b(?:united\s+states|\busa\b|new\s+york|california|delaware|us\s+district\s+court|sdny|aaa|jams)\b", re.I)),
    ("DE", re.compile(r"德国|法兰克福|慕尼黑|柏林|\b(?:germany|frankfurt|munich|berlin)\b", re.I)),
    ("FR", re.compile(r"法国|巴黎|\b(?:france|paris)\b", re.I)),
    ("EU", re.compile(r"欧盟|欧洲经济区|\b(?:european\s+union|\beu\b|\beea\b)\b", re.I)),
    ("CH", re.compile(r"瑞士|苏黎世|日内瓦|\b(?:switzerland|zurich|zürich|geneva)\b", re.I)),
    ("TZ", re.compile(r"坦桑尼亚|达累斯萨拉姆|\b(?:tanzania|dar\s+es\s+salaam)\b", re.I)),
    ("AE", re.compile(r"迪拜|阿布扎比|阿联酋|\b(?:dubai|abu\s+dhabi|uae|difc)\b", re.I)),
    ("NL", re.compile(r"荷兰|阿姆斯特丹|\b(?:netherlands|amsterdam)\b", re.I)),
    ("JP", re.compile(r"日本|东京|\b(?:japan|tokyo)\b", re.I)),
    ("KR", re.compile(r"韩国|首尔|\b(?:korea|seoul)\b", re.I)),
    ("AU", re.compile(r"澳大利亚|悉尼|\b(?:australia|sydney)\b", re.I)),
    ("CA", re.compile(r"加拿大|多伦多|\b(?:canada|toronto)\b", re.I)),
    ("RU", re.compile(r"俄罗斯|莫斯科|\b(?:russia|moscow)\b", re.I)),
    ("KY", re.compile(r"开曼|\b(?:cayman)\b", re.I)),
    ("VG", re.compile(r"\b(?:bvi|british\s+virgin\s+islands)\b", re.I)),
    ("IN", re.compile(r"印度|孟买|新德里|班加罗尔|\b(?:india|mumbai|new\s+delhi|delhi|bengaluru|bangalore|chennai|hyderabad)\b", re.I)),
    ("BR", re.compile(r"巴西|圣保罗|\b(?:brazil|brasil|s[aã]o\s+paulo|rio\s+de\s+janeiro)\b", re.I)),
    ("MX", re.compile(r"墨西哥|\b(?:mexico|m[ée]xico)\b", re.I)),
    ("ZA", re.compile(r"南非|约翰内斯堡|\b(?:south\s+africa|johannesburg|cape\s+town)\b", re.I)),
    ("NG", re.compile(r"尼日利亚|拉各斯|\b(?:nigeria|lagos)\b", re.I)),
    ("KE", re.compile(r"肯尼亚|内罗毕|\b(?:kenya|nairobi)\b", re.I)),
    ("ID", re.compile(r"印度尼西亚|印尼|雅加达|\b(?:indonesia|jakarta)\b", re.I)),
    ("VN", re.compile(r"越南|河内|胡志明|\b(?:vietnam|hanoi|ho\s+chi\s+minh)\b", re.I)),
    ("TH", re.compile(r"泰国|曼谷|\b(?:thailand|bangkok)\b", re.I)),
    ("MY", re.compile(r"马来西亚|吉隆坡|\b(?:malaysia|kuala\s+lumpur)\b", re.I)),
    ("PH", re.compile(r"菲律宾|马尼拉|\b(?:philippines|manila)\b", re.I)),
    ("SA", re.compile(r"沙特|利雅得|\b(?:saudi\s+arabia|riyadh)\b", re.I)),
    ("IL", re.compile(r"以色列|特拉维夫|\b(?:israel|tel\s+aviv)\b", re.I)),
    ("TR", re.compile(r"土耳其|伊斯坦布尔|\b(?:turkey|t[üu]rkiye|istanbul)\b", re.I)),
    ("IT", re.compile(r"意大利|米兰|罗马|\b(?:italy|italia|milan|rome)\b", re.I)),
    ("ES", re.compile(r"西班牙|马德里|\b(?:spain|espa[ñn]a|madrid|barcelona)\b", re.I)),
    ("BE", re.compile(r"比利时|布鲁塞尔|\b(?:belgium|brussels)\b", re.I)),
    ("AT", re.compile(r"奥地利|维也纳|\b(?:austria|vienna|wien)\b", re.I)),
    ("SE", re.compile(r"瑞典|斯德哥尔摩|\b(?:sweden|stockholm)\b", re.I)),
    ("PL", re.compile(r"波兰|华沙|\b(?:poland|warsaw)\b", re.I)),
    ("IE", re.compile(r"爱尔兰|都柏林|\b(?:ireland|dublin)\b", re.I)),
    ("NZ", re.compile(r"新西兰|奥克兰|\b(?:new\s+zealand|auckland)\b", re.I)),
    ("CN", re.compile(r"中国境内|中国内地|中国大陆|上海|北京|深圳|广州|贸仲|\b(?:mainland\s+china|the\s+prc|cietac|shanghai|beijing|shenzhen)\b", re.I)),
    ("OVERSEAS", re.compile(r"境外|海外|外国(?:法院|司法|执法|诉讼|仲裁)|\b(?:overseas|offshore|foreign\s+(?:counsel|proceeding|court|arbitration))\b", re.I)),
)

_UNLISTED_DEST_CUE_RE = re.compile(
    r"(?:法院|仲裁(?:委|庭|院)?|监管|律师|客户|总部|子公司|办事处|"
    r"\b(?:court|tribunal|arbitration|counsel|regulator|authority|headquarters|subsidiary|office|ministry|commission|in\s+[A-Z][a-z]{2,})\b)",
    re.I,
)

_REGULATED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sensitive_personal", re.compile(
        r"医疗|病历|健康数据|生物识别|身份证号|护照号|银行卡号|薪酬|工资表|敏感个人(?:信息|数据)"
        r"|\b(?:sensitive\s+personal\s+data|medical\s+(?:records?|personal\s+data|data)|health\s+data|"
        r"gesundheitsdaten|donn[ée]es\s+de\s+sant[ée]|hipaa|biometric|passport\s+number|"
        r"national\s+id|nric|social\s+security|payroll|salary\s+records?)\b",
        re.I,
    )),
    ("personal_data", re.compile(
        r"个人(?:信息|数据)|员工(?:信息|档案|数据|名单)|客户(?:信息|档案|个人数据|数据)|人力资源"
        r"|\b(?:personal\s+data|personally\s+identifiable|pii|employee\s+(?:data|records?|files?|roster)|"
        r"hr\s+(?:records?|data|files?)|customer\s+(?:data|records?|profiles?)|client\s+data|"
        r"data\s+subjects?|personenbezogene\s+daten|mitarbeiterdaten|kundendaten|"
        r"donn[ée]es\s+personnelles|donn[ée]es\s+[àa]\s+caract[èe]re\s+personnel|datos\s+personales)\b",
        re.I,
    )),
    ("export_controlled", re.compile(
        r"出口管制|军民两用|受控技术|\b(?:export[\s-]controlled|\bear\b|\bitar\b|dual[\s-]use|eccn|controlled\s+technology)\b",
        re.I,
    )),
    ("state_secret", re.compile(r"国家秘密|涉密|\b(?:state\s+secrets?|classified\s+information)\b", re.I)),
    ("important_data", re.compile(
        r"重要数据|核心数据|关键信息基础设施|\b(?:important\s+data|core\s+data|critical\s+information\s+infrastructure)\b",
        re.I,
    )),
)


def normalize_jurisdiction(raw: str | None) -> str:
    cleaned = str(raw or "").strip().upper()
    if not cleaned:
        return ""
    if cleaned in _JURISDICTION_ALIASES:
        return _JURISDICTION_ALIASES[cleaned]
    if re.fullmatch(r"[A-Z]{2,3}", cleaned):
        return cleaned
    return cleaned


def _profile_for(origin: str) -> TransferRegimeProfile:
    norm = normalize_jurisdiction(origin)
    if norm in _EEA_CODES:
        return REGIME_PROFILES["EU"]
    if norm in REGIME_PROFILES:
        return REGIME_PROFILES[norm]
    return TransferRegimeProfile(
        code=norm or "UNKNOWN",
        regime=f"{norm or 'Origin'} Cross-Border Data Transfer Law (Generic Fail-Safe Review)",
        issue_code=GENERIC_ISSUE,
        regulated_categories=_ALL_REGULATED,
        require_regulated_data=True,
    )


def _same_transfer_zone(origin: str, dest: str) -> bool:
    o = normalize_jurisdiction(origin)
    d = normalize_jurisdiction(dest)
    if not o or not d or d == "OVERSEAS":
        return False
    if o == d:
        return True
    if o in _EEA_CODES and d in _EEA_CODES:
        return True
    return False


class ReviewTransfer(Record):
    op: Literal["review_data_transfer"] = "review_data_transfer"
    id: Id
    check_id: Id
    jurisdiction: Id = "CN"
    proceeding_id: Id | None = None
    purpose: Id
    recipient: Id
    reason: Id
    outcome: Literal["CLEARED", "BLOCKED"]
    at: AwareDatetime


class TransferRecord(ReviewTransfer):
    by: Id
    file_hash: Id


def involved_proceedings(state, check):
    tasks = state.intake.tasks
    ids = {task.proceeding_id for task in tasks.values() if task.created_from == check.deliverable_id and task.proceeding_id}
    brief = state.intake.briefs.get(getattr(check, "brief_id", None))
    if brief and (task := tasks.get(brief.task_id)) and task.proceeding_id:
        ids.add(task.proceeding_id)
    return ids or set(state.intake.proceedings)


def _linked_evidence(state, check):
    from ..positions import refs

    linked = refs(state, check.deliverable_id)
    if getattr(check, "brief_id", None):
        linked |= refs(state, check.brief_id)
    explicit = getattr(check, "evidence_ids", None)
    if explicit:
        linked |= set(explicit)
    return [
        item for item in state.evidence.values()
        if linked.intersection({item.doc_id, item.evidence_id})
    ]


def _item_origins(item) -> set[str]:
    origins: set[str] = set()
    for name in ("data_origin_jurisdictions", "storage_jurisdiction", "storage_country", "storage_location", "data_residency"):
        value = item.metadata.get(name)
        if not value:
            continue
        vals = value if isinstance(value, list) else [value]
        for v in vals:
            code = normalize_jurisdiction(str(v))
            if code:
                origins.add(code)
    corpus = "\n".join([item.title or "", *(b.text for b in item.blocks.values())])
    for code, pattern in _ORIGIN_TEXT_PATTERNS:
        if pattern.search(corpus):
            origins.add(code)
    return origins


def _item_categories(item) -> set[str]:
    cats: set[str] = set()
    raw = item.metadata.get("data_categories")
    if raw:
        vals = raw if isinstance(raw, list) else [raw]
        for v in vals:
            s = str(v).strip().lower()
            if s:
                cats.add(s)
    corpus = "\n".join([item.title or "", *(b.text for b in item.blocks.values())])
    for cat, pattern in _REGULATED_PATTERNS:
        if pattern.search(corpus):
            cats.add(cat)
    if not cats:
        cats.add("commercial_general")
    return cats


def _destination_jurisdictions(state, check, purpose, recipient) -> set[str]:
    dests: set[str] = set()
    explicit = getattr(check, "destination_jurisdiction", None)
    if explicit:
        code = normalize_jurisdiction(explicit)
        if code:
            dests.add(code)
    texts = [purpose or "", recipient or ""]
    texts += [
        state.intake.proceedings[p].forum
        for p in involved_proceedings(state, check)
        if p in state.intake.proceedings
    ]
    combined = "\n".join(t for t in texts if t)
    for code, pattern in _DEST_PATTERNS:
        if pattern.search(combined):
            dests.add(code)
    if not dests and combined.strip() and _UNLISTED_DEST_CUE_RE.search(combined):
        # Fail-safe global fallback: an explicit destination/forum outside the known country table
        # is treated as an unlisted foreign destination rather than silently skipped.
        dests.add("OVERSEAS")
    return dests


def local_material(state, check):
    return any("CN" in _item_origins(item) for item in _linked_evidence(state, check))


def evaluate_transfer(state, check, purpose=None, recipient=None) -> dict | None:
    """Evaluate global cross-border transfer review requirements without defaulting to a single country."""
    if check.audience == Audience.INTERNAL_TEAM:
        return None
    items = _linked_evidence(state, check)
    dests = _destination_jurisdictions(state, check, purpose, recipient)
    triggered_origins: list[str] = []
    triggered_categories: set[str] = set()
    regimes: list[str] = []

    for item in items:
        origins = _item_origins(item)
        cats = _item_categories(item)
        for origin in sorted(origins):
            profile = _profile_for(origin)
            foreign_dests = {
                d for d in dests
                if not _same_transfer_zone(origin, d) and d not in profile.adequacy_set
            }
            if not foreign_dests:
                continue
            if profile.require_regulated_data and not (cats & profile.regulated_categories):
                continue
            canonical_origin = "EU" if origin in _EEA_CODES else origin
            if canonical_origin not in triggered_origins:
                triggered_origins.append(canonical_origin)
            triggered_categories.update(cats)
            if profile.regime not in regimes:
                regimes.append(profile.regime)

    if not triggered_origins and getattr(check, "transfer_declared", False):
        declared_origins = sorted({
            ("EU" if o in _EEA_CODES else o)
            for item in items
            for o in _item_origins(item)
        })
        triggered_origins = declared_origins or ["CROSS_BORDER"]
        regimes = [_profile_for(o).regime for o in triggered_origins]

    if not triggered_origins:
        return None

    issue = ISSUE if "CN" in triggered_origins else GENERIC_ISSUE
    return {
        "issue": issue,
        "origin_jurisdictions": triggered_origins,
        "destination_jurisdictions": sorted(dests),
        "data_categories": sorted(triggered_categories),
        "regimes": regimes,
    }


def requires_review(state, check, purpose, recipient):
    return evaluate_transfer(state, check, purpose, recipient) is not None


def review_issue(state, check, purpose=None, recipient=None) -> str | None:
    report = evaluate_transfer(state, check, purpose, recipient)
    return report["issue"] if report else None


def _jurisdiction_matches(grant_jurisdictions, jurisdiction: str) -> bool:
    target = normalize_jurisdiction(jurisdiction)
    if not target:
        return False
    normalized_grants = {normalize_jurisdiction(j) for j in grant_jurisdictions if str(j).strip()}
    if target == "CN":
        return "CN" in normalized_grants
    if target == "EU":
        return bool(normalized_grants & _EEA_CODES)
    if target in _EEA_CODES:
        return target in normalized_grants or "EU" in normalized_grants or "EEA" in normalized_grants
    return target in normalized_grants


def qualified(state, actor, proceeding_id, at, jurisdiction="CN"):
    return any(g.user_id == actor and g.role in {"lead_counsel", "local_counsel"} and g.active_at(at)
               and (not g.scope or proceeding_id in g.scope)
               and _jurisdiction_matches(g.jurisdictions, jurisdiction)
               for g in state.authority.grants)


def _review_covers_origin(review_jurisdiction: str, required_origins: list[str]) -> bool:
    norm = normalize_jurisdiction(review_jurisdiction)
    if not norm:
        return False
    if "CN" in required_origins and norm != "CN":
        return False
    concrete = [o for o in required_origins if o != "CROSS_BORDER"]
    if not concrete:
        return True
    for req in concrete:
        if req == norm:
            return True
        if req == "EU" and norm in _EEA_CODES:
            return True
        if req in _EEA_CODES and norm in {"EU", "EEA", req}:
            return True
    return False


def pending(state, check, at, purpose=None, recipient=None):
    report = evaluate_transfer(state, check, purpose, recipient)
    latest = next((r for r in reversed(state.release.transfer_reviews.values()) if r.check_id == check.id), None)
    if not latest:
        return report is not None
    required_origins = report["origin_jurisdictions"] if report else (["CN"] if local_material(state, check) else [])
    if required_origins and not _review_covers_origin(latest.jurisdiction, required_origins):
        return True
    return (latest.outcome != "CLEARED" or latest.file_hash != check.file_hash
            or (purpose is not None and latest.purpose != purpose)
            or (recipient is not None and latest.recipient != recipient)
            or not qualified(state, latest.by, latest.proceeding_id, at or datetime.now(timezone.utc), latest.jurisdiction))


def review_transfer(state, op, ctx):
    from ...ledger.registry import stale
    from . import _checked_id

    _checked_id(state, op.id)
    check = state.release.checks.get(op.check_id)
    report = evaluate_transfer(state, check, op.purpose, op.recipient) if check else None
    if not check or report is None:
        raise LedgerInvariantError("LIT_TRANSFER_SCOPE_REQUIRED")
    if op.proceeding_id is not None and op.proceeding_id not in involved_proceedings(state, check):
        raise LedgerInvariantError("LIT_TRANSFER_SCOPE_REQUIRED")
    if not _review_covers_origin(op.jurisdiction, report["origin_jurisdictions"]):
        raise LedgerInvariantError("LIT_TRANSFER_SCOPE_REQUIRED")
    if not qualified(state, ctx.identity, op.proceeding_id, op.at, op.jurisdiction):
        raise LedgerInvariantError("LIT_JURISDICTION_QUALIFICATION_REQUIRED")
    if state.rev != check.pins.ledger_rev or stale(check.pins, state, at=op.at):
        raise LedgerInvariantError("LIT_RELEASE_STALE")
    state.release.transfer_reviews[op.id] = TransferRecord(**op.model_dump(), by=ctx.identity, file_hash=check.file_hash)
    # Only this scoped review advances the check. Evidence, authority and document pins remain unchanged.
    check.pins = check.pins.model_copy(update={"ledger_rev": state.rev + 1})


def permits_download(state, artifact_id, fingerprint, *, source_id=None, export_id=None):
    """A saved download link still needs a current release for the bytes it serves."""
    now = datetime.now(timezone.utc)
    if export_id is not None:
        issued = state.release.exports.get(export_id)
        decision = issued and state.release.decisions.get(issued.decision_id)
        check = decision and state.release.checks.get(decision.check_id)
        return bool(check and check.target_id == source_id and issued.file_hash == fingerprint
                    and state.release.export_problem(state, decision, fingerprint, now) is None)
    # Older clean Word downloads retain the reviewed draft reference but no export id.
    # Native documents may themselves be the reviewed version.
    issued_checks = {state.release.decisions[e.decision_id].check_id for e in state.release.exports.values()
                     if e.decision_id in state.release.decisions}
    registered = [c for c in state.release.checks.values() if c.target_id in {source_id, artifact_id}
                  and c.id in issued_checks]
    if registered:
        check = registered[-1]
        return any(d.check_id == check.id and
                   state.release.export_problem(state, d, fingerprint, now) is None
                   for d in state.release.decisions.values())
    # Fail-closed in active W2 matters: unregistered redlines and unapproved client/external
    # deliverables MUST NOT bypass release approval by default.
    if state.release.is_w2(state):
        matching = [c for c in state.release.checks.values() if c.target_id in {source_id, artifact_id}]
        if not matching:
            return False
        check = matching[-1]
        return any(decision.check_id == check.id and
                   state.release.export_problem(state, decision, fingerprint, now) is None
                   for decision in state.release.decisions.values())
    reviewed = {entry.check_id for entry in state.release.transfer_reviews.values()}
    candidates = [check for check in state.release.checks.values()
                  if check.target_id == artifact_id and
                  (check.audience in {Audience.OPPOSING, Audience.TRIBUNAL, Audience.PUBLIC_RECORD}
                   or check.id in reviewed or requires_review(state, check, None, None))]
    if not candidates:
        return not any(draft.body_artifact_ref == artifact_id and requires_review(state, draft, None, None)
                       for draft in state.deliverables.values())
    check = candidates[-1]
    return any(decision.check_id == check.id and
               state.release.export_problem(state, decision, fingerprint, now) is None
               for decision in state.release.decisions.values())
