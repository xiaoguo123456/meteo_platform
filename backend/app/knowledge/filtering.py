"""两级文章内容过滤与知识结构化引擎（规则快筛 + LLM 语义评审与要点提纯）。

设计目标：
- 仅保留对【功率预测与气象 / 电力现货与交易 / 储能与虚拟电厂 / 核心政策与市场规则】有实质技术、数据、复盘或条款解析价值的文章；
- 精准拦截公司宣传软文、融资喜报、获奖榜单、战略签约、领导调研、招聘启事、节庆放假、实训营/培训班招生结业等噪音内容；
- 无论是否配置 LLM 均能稳定运行：未配置 LLM 或配额不足时优雅回退到规则引擎。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .store import METRIC_TYPE_LABELS, RULE_DIM_LABELS, VALID_CATEGORIES

log = logging.getLogger("app.knowledge.filtering")

# ── 第一级：四大主题核心专业词库（权重越高代表硬核技术/交易密度越高） ─────────────

DOMAIN_KEYWORDS: dict[str, tuple[tuple[str, float], ...]] = {
    "power_forecast": (
        ("功率预测", 4.0),
        ("风功率", 3.5),
        ("光伏功率", 3.5),
        ("风电预测", 3.5),
        ("光伏预测", 3.5),
        ("气象大模型", 3.5),
        ("数值天气预报", 3.5),
        ("数值预报", 3.0),
        ("集合预报", 3.0),
        ("辐照度", 3.0),
        ("太阳辐射", 2.5),
        ("轮毂高度", 3.0),
        ("风速预测", 3.0),
        ("气象预测", 2.5),
        ("能源气象", 3.0),
        ("电力气象", 3.0),
        ("新能源出力", 2.5),
        ("置信出力", 3.0),
        ("极端天气", 2.0),
        ("寒潮", 1.8),
        ("来水", 2.0),
        ("径流", 2.5),
        ("弃风", 2.5),
        ("弃光", 2.5),
        ("ECMWF", 2.5),
        ("OpenET", 2.5),
        ("旷冥", 2.5),
        ("天机气象", 2.5),
        ("NWP", 3.0),
        ("WRF", 2.5),
        ("超短期", 2.5),
        ("短期预测", 2.5),
        ("中长期气象", 2.5),
        ("负荷预测", 3.0),
    ),
    "spot_trading": (
        ("电力现货", 4.0),
        ("现货市场", 3.5),
        ("现货电价", 4.0),
        ("出清电价", 4.0),
        ("日前电价", 4.0),
        ("实时电价", 4.0),
        ("节点电价", 4.0),
        ("竞价空间", 4.5),
        ("日前-实时", 3.5),
        ("价差预测", 4.0),
        ("DART", 3.0),
        ("LMP", 3.0),
        ("负电价", 4.0),
        ("零电价", 3.5),
        ("地板价", 3.0),
        ("天花板价", 3.0),
        ("SCUC", 4.0),
        ("SCED", 4.0),
        ("报量报价", 3.5),
        ("报价策略", 3.5),
        ("申报策略", 3.5),
        ("交易策略", 3.0),
        ("电价预测", 4.0),
        ("日滚动", 3.5),
        ("批零倒挂", 3.5),
        ("结算试运行", 3.5),
        ("连续结算", 3.5),
        ("省间现货", 3.5),
        ("峰谷价差", 3.0),
        ("分时电价", 2.5),
        ("中长期衔接", 3.0),
        ("出清", 2.5),
        ("交易复盘", 3.5),
        ("现货复盘", 4.0),
        ("运行情况分析", 3.0),
        ("偏差考核", 3.0),
        ("偏差结算", 3.0),
        ("电力交易", 2.5),
        ("电力市场", 2.8),
        ("全国电力市场", 3.5),
        ("中长期交易", 3.5),
        ("中长期价格", 3.5),
        ("年度交易", 3.0),
        ("年度签约", 3.0),
        ("月度交易", 2.8),
        ("批发市场", 2.8),
        ("零售市场", 2.8),
        ("批零", 2.8),
        ("售电公司", 2.0),
        ("燃煤基准价", 2.5),
        ("价格分化", 2.5),
    ),
    "storage_vpp": (
        ("独立储能", 3.5),
        ("共享储能", 3.0),
        ("配建储能", 3.5),
        ("新型储能", 2.5),
        ("储能套利", 4.0),
        ("充放电策略", 4.0),
        ("虚拟电厂", 3.5),
        ("VPP", 3.0),
        ("辅助服务", 3.0),
        ("调频市场", 3.5),
        ("调峰市场", 3.5),
        ("一次调频", 3.0),
        ("二次调频", 3.0),
        ("AGC", 2.5),
        ("爬坡", 2.5),
        ("转动惯量", 3.0),
        ("容量电价", 3.5),
        ("可靠容量", 3.5),
        ("需求响应", 3.0),
        ("算电协同", 2.5),
        ("绿电直连", 3.0),
        ("源网荷储", 2.5),
        ("聚合商", 2.5),
        ("负荷聚合", 3.0),
    ),
    "policy_rules": (
        ("136号文", 4.5),
        ("394号文", 4.5),
        ("114号文", 4.0),
        ("813号文", 4.0),
        ("机制电价", 4.5),
        ("机制电量", 4.5),
        ("差价结算", 4.0),
        ("实施细则", 3.5),
        ("交易规则", 3.5),
        ("交易方案", 3.0),
        ("结算细则", 3.5),
        ("代理购电", 3.0),
        ("系统运行费", 3.5),
        ("两个细则", 3.5),
        ("绿电交易", 2.5),
        ("绿证", 2.0),
        ("容量补偿", 3.5),
        ("电力市场基本规则", 4.0),
        ("征求意见稿", 3.0),
        ("政策解读", 2.5),
        ("规则解读", 3.5),
        ("超额收益回收", 4.0),
        ("零售市场实施细则", 3.5),
    ),
}

# 硬拦截标题词：只要标题命中，极大概率属于公司宣传/招聘/放假/培训/获奖/签约/行政新闻
HARD_EXCLUDE_TITLE_TERMS: tuple[tuple[str, str], ...] = (
    ("招聘", "招聘启事"),
    ("诚聘", "招聘启事"),
    ("热招", "招聘启事"),
    ("校招", "招聘启事"),
    ("社招", "招聘启事"),
    ("实习生招募", "招聘启事"),
    ("加入我们", "招聘启事"),
    ("招聘诈骗", "企业声明通告"),
    ("严正声明", "企业声明通告"),
    ("放假通知", "节庆与放假通知"),
    ("春节快乐", "节庆祝福"),
    ("新春快乐", "节庆祝福"),
    ("新年贺词", "节庆祝福"),
    ("中秋快乐", "节庆祝福"),
    ("端午安康", "节庆祝福"),
    ("国庆快乐", "节庆祝福"),
    ("元旦快乐", "节庆祝福"),
    ("妇女节", "节庆活动"),
    ("团建", "企业文化动态"),
    ("年会", "企业文化动态"),
    ("周年庆", "企业品牌宣传"),
    ("实训营", "培训招生/结业动态"),
    ("培训班", "培训招生/结业动态"),
    ("中级工", "培训招生/结业动态"),
    ("圆满收官", "活动/培训宣传通稿"),
    ("圆满落幕", "活动/培训宣传通稿"),
    ("圆满结业", "培训结业通稿"),
    ("圆满结束", "活动宣传通稿"),
    ("顺利结业", "培训结业通稿"),
    ("招生简章", "培训招生通稿"),
    ("火热报名", "活动/培训报名通稿"),
    ("报名开启", "活动/培训报名通稿"),
    ("邀您共赴", "展会/活动邀请"),
    ("展位号", "展会宣传"),
    ("展会直击", "展会宣传"),
    ("精彩亮相", "展会/品牌宣传"),
    ("重磅亮相", "展会/品牌宣传"),
    ("完成融资", "融资新闻通稿"),
    ("三轮融资", "融资新闻通稿"),
    ("Pre-A轮", "融资新闻通稿"),
    ("登陆A股", "上市/品牌宣传通稿"),
    ("战略合作", "合作签约通稿"),
    ("达成合作", "合作签约通稿"),
    ("签署合作", "合作签约通稿"),
    ("签约仪式", "合作签约通稿"),
    ("携手共进", "合作宣传通稿"),
    ("荣获", "获奖喜报通稿"),
    ("荣登", "榜单/荣誉宣传"),
    ("夺冠", "获奖喜报通稿"),
    ("重磅大奖", "获奖喜报通稿"),
    ("喜报", "获奖喜报通稿"),
    ("祝贺", "获奖喜报通稿"),
    ("入选", "榜单/荣誉宣传"),
    ("专精特新", "企业荣誉宣传"),
    ("高新技术企业", "企业荣誉宣传"),
    ("莅临", "领导调研/来访新闻"),
    ("调研指导", "领导调研/来访新闻"),
    ("考察交流", "企业来访交流新闻"),
    ("走访交流", "企业来访交流新闻"),
    ("高端交流", "企业交流通稿"),
    ("音乐专辑", "非技术品牌活动"),
    ("乔迁", "企业行政动态"),
    ("中标公示", "中标喜报通稿"),
    ("首家中标", "中标喜报通稿"),
)

# 正文宣传/软文特征词（累计权重判定软文浓度）
SOFT_PROMO_BODY_TERMS: tuple[tuple[str, float], ...] = (
    ("联系我们", 1.2),
    ("立即咨询", 1.5),
    ("预约演示", 2.0),
    ("扫码关注", 1.0),
    ("扫码报名", 2.5),
    ("商务合作", 1.5),
    ("客户案例", 1.5),
    ("战略合作协议", 2.5),
    ("颁发证书", 2.5),
    ("合影留念", 3.0),
    ("致辞表示", 2.0),
    ("表示热烈欢迎", 3.0),
    ("一行莅临", 3.5),
    ("荣获", 2.0),
    ("领投", 3.0),
    ("跟投", 2.5),
    ("完成融资", 3.5),
    ("招聘岗位", 4.0),
    ("投递简历", 4.0),
    ("薪资面议", 4.0),
    ("结业证书", 3.0),
    ("讲师阵容", 2.5),
    ("课程大纲", 2.0),
    ("早鸟价", 3.5),
    ("欢迎垂询", 2.0),
)

# 硬核量化/规则证据信号（用来保护真正有数据/公式/细则的技术文不被误杀）
TECHNICAL_EVIDENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\d+(?:\.\d+)?\s*(?:元/兆瓦时|元/MWh|元/kWh|元/度|分/度|厘/度|MW|GW|MWh|GWh|kW)", re.I),
    re.compile(r"(?:发改|国能|能监)[^\n]{0,12}[〔\[]20\d{2}[〕\]]\s*\d+号"),
    re.compile(r"(?:第[一二三四五六七八九十百]+条|V\d+\.\d+版|实施细则|交易规则|清算|出清)"),
    re.compile(r"(?:MAPE|RMSE|MAE|准确率|偏差率|相关性|回归|优化模型|神经网络|Transformer|GNN|LSTM|SCUC|SCED)", re.I),
)

PROVINCE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("广东", ("广东", "粤")),
    ("山东", ("山东",)),
    ("山西", ("山西",)),
    ("甘肃", ("甘肃", "河西", "河东")),
    ("蒙西", ("蒙西", "内蒙古西部", "内蒙古电力")),
    ("蒙东", ("蒙东", "内蒙古东部")),
    ("四川", ("四川", "川西")),
    ("安徽", ("安徽",)),
    ("浙江", ("浙江",)),
    ("江苏", ("江苏",)),
    ("湖北", ("湖北",)),
    ("湖南", ("湖南",)),
    ("福建", ("福建",)),
    ("河南", ("河南",)),
    ("河北南网", ("河北南网", "冀南")),
    ("冀北", ("冀北",)),
    ("河北", ("河北",)),
    ("陕西", ("陕西",)),
    ("辽宁", ("辽宁",)),
    ("吉林", ("吉林",)),
    ("黑龙江", ("黑龙江",)),
    ("新疆", ("新疆",)),
    ("宁夏", ("宁夏",)),
    ("青海", ("青海",)),
    ("广西", ("广西",)),
    ("云南", ("云南",)),
    ("贵州", ("贵州",)),
    ("海南", ("海南",)),
    ("江西", ("江西",)),
    ("重庆", ("重庆",)),
    ("上海", ("上海",)),
    ("北京", ("北京",)),
    ("天津", ("天津",)),
    ("南方区域", ("南方区域", "南方五省", "南网")),
    ("省间", ("省间现货", "跨省跨区", "跨经营区")),
)

_LLM_STRUCTURED_RULES = """结构化台账抽取严格要求（宁缺毋滥，严禁编造原文未出现的数字或条款；输出紧凑 JSON，每条 evidence 不超过 50 字）：
- metrics（最多 8 条）：仅抽原文明确给出「省份/全国 + 具体数值」的电价、价差、负电价、机制电价/电量、绿电价值、储能收益、预测误差、电量或消纳指标。
  metric_type 仅限：day_ahead_price | realtime_price | price_spread | negative_price | mechanism_price | green_value | storage_revenue | forecast_accuracy | market_volume | curtailment | other
  字段：{"province":"省份或全国","period":"周期如2026-H1/2026-05/丰水期","metric_type":"枚举值","metric_label":"简短指标名","power_type":"全市场/风电/光伏/水电/火电/独立储能/用户侧","value_num":数字或null,"value_text":"原始数值或区间如263.82或0.20~0.4012","unit":"元/MWh或元/kWh或%等","evidence":"不超过50字的原文依据句"}
- policy_changes（最多 5 条）：仅抽原文明确提及的电力市场政策/规则条款或参数变动（如机制电量、考核区间、价格上下限、容量电价、储能调频/调峰补偿、分时电价、绿电直连）。
  rule_dim 仅限：mechanism_price | deviation_settlement | price_limits | capacity_price | storage_ancillary | tou_tariff | green_direct | market_entry | other
  字段：{"province":"省份或全国","policy_name":"文号或政策简称","effective_date":"生效时间如2026-04或空字符串","rule_dim":"枚举值","change_summary":"一句话概括核心参数变化","impact_target":"受影响主体或方向如利好独立储能","evidence":"不超过50字的原文依据句"}
- drivers（最多 4 条）：仅抽原文明确论述了「气象/来水/新能源出力/负荷物理因子 -> 供需/竞价空间 -> 电价异动」的因果复盘案例。
  字段：{"province":"省份或全国","period":"时段或季节","meteo_factor":"气象或物理驱动因子","market_mechanism":"竞价空间与电价传导机制","strategy_hint":"交易或预测策略启示","evidence":"不超过50字的原文依据句"}"""

_LLM_SYSTEM_PROMPT = f"""你是电力气象与电力市场投研知识库的资深审核编辑与数据抽取专家。
你的任务是严格甄别行业文章，**只保留**对「新能源功率预测 / 气象预报建模 / 电力现货交易 / 竞价空间与电价复盘 / 储能与虚拟电厂交易优化 / 电力市场政策与规则解读」有实质信息价值的专业内容；并对保留文章同步抽取结构化台账。

必须淘汰（keep=false）的内容类型：
1. 公司宣传软文、产品推销广告（只有功能吹嘘或泛泛口号，没有实质算法原理、实测数据、市场复盘或规则拆解）；
2. 融资新闻、获奖喜报、榜单入选、战略合作签约、领导调研/来访交流、企业动态、年会团建；
3. 培训班/实训营招生或结业通稿、展会邀请/展位宣传、招聘启事、节日祝福、播客/专辑宣发；
4. 与功率预测、气象、电力交易、储能、电网市场规则无关的泛行业水文。

必须保留（keep=true）的内容类型：
1. 单省/多省现货市场月报、周报、复盘、异常电价归因、竞价空间/供需边界分析；
2. 风光功率预测、负荷预测、气象大模型、电价预测、SCUC/SCED 出清或报价策略等技术方法论与实证分析；
3. 储能套利/容量电价/辅助服务/虚拟电厂参与电力市场的量化测算与实盘机制分析；
4. 国家或省级电力市场政策、交易规则、结算细则、136号文机制电价等实质性条款解读与影响测算。

{_LLM_STRUCTURED_RULES}

严格仅输出一个紧凑单行 JSON 对象，不要附加任何解释或 Markdown 代码块，字段如下：
{{"keep":true,"relevance_score":80,"category":"spot_trading","reject_reason":"","summary":"80-180字核心结论","key_points":["3到5条要点"],"provinces":["最多5个省份或全国"],"tags":["3到6个标签"],"metrics":[],"policy_changes":[],"drivers":[]}}
其中 category 仅限 power_forecast | spot_trading | storage_vpp | policy_rules | other；relevance_score 为 0-100 整数（>=60 才可 keep=true）；若 keep=false，reject_reason 用 15-40 字说明原因，且 metrics/policy_changes/drivers 必须为空数组 []。"""

_LLM_EXTRACT_ONLY_PROMPT = f"""你是电力气象与电力市场投研数据抽取专家。
请从给定的已入库专业文章中，严格依据原文事实抽取三类半结构化台账。
{_LLM_STRUCTURED_RULES}

严格仅输出一个紧凑单行 JSON 对象，不要缩进换行、不要附加解释或 Markdown 代码块：
{{"metrics":[],"policy_changes":[],"drivers":[]}}"""


@dataclass
class FilterDecision:
    keep: bool
    relevance_score: float
    category: str
    filter_stage: str  # 'rule' | 'llm' | 'manual'
    filter_reason: str
    summary: str = ""
    key_points: list[str] = field(default_factory=list)
    provinces: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    policy_changes: list[dict[str, Any]] = field(default_factory=list)
    drivers: list[dict[str, Any]] = field(default_factory=list)
    llm_model: str = ""
    llm_called: bool = False


def extract_provinces(text: str, max_items: int = 6) -> list[str]:
    found: list[str] = []
    if not text:
        return found
    for canonical, aliases in PROVINCE_ALIASES:
        # 避免“河北南网”与“河北”重复计数
        if canonical == "河北" and ("河北南网" in found or "冀北" in found):
            continue
        for alias in aliases:
            if len(alias) == 1:
                continue
            if alias in text:
                if canonical not in found:
                    found.append(canonical)
                break
        if len(found) >= max_items:
            break
    if not found and ("全国" in text or "各省" in text or "省级" in text):
        found.append("全国")
    return found


def _split_custom_terms(raw: str) -> list[str]:
    if not raw:
        return []
    return [t.strip() for t in re.split(r"[,，;；\n]+", raw) if t.strip()]


def build_extractive_summary(title: str, text: str, max_len: int = 180) -> tuple[str, list[str]]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return (title or "")[:max_len], []
    # 按中文句号/换行切句，优先挑含数字或领域词的高信息密度句子
    raw_sents = re.split(r"[。！？!?；;\n]+", clean)
    scored: list[tuple[float, int, str]] = []
    for idx, s in enumerate(raw_sents):
        st = s.strip()
        if len(st) < 16 or len(st) > 160:
            continue
        if any(bad in st for bad in ("扫码关注", "联系我们", "版权所有", "ICP备", "免责声明", "点击阅读原文")):
            continue
        sc = 0.0
        if idx < 4:
            sc += 1.5
        if re.search(r"\d+(?:\.\d+)?(?:%|元|MW|GW|万千瓦|亿千瓦时|小时|分)", st, re.I):
            sc += 2.5
        for kws in DOMAIN_KEYWORDS.values():
            for kw, w in kws:
                if kw in st:
                    sc += min(w, 2.0) * 0.4
        scored.append((sc, idx, st))

    if not scored:
        return clean[:max_len], []

    top_for_summary = sorted(scored[:25], key=lambda x: (-x[0], x[1]))[:3]
    top_for_summary.sort(key=lambda x: x[1])
    summary = "。".join(s for _, _, s in top_for_summary)
    if summary and not summary.endswith("。"):
        summary += "。"
    if len(summary) > max_len:
        summary = summary[: max_len - 1].rstrip("，、； ") + "…"

    top_points = [s for _, _, s in sorted(scored, key=lambda x: (-x[0], x[1]))[:4]]
    return summary, top_points


def evaluate_by_rules(
    title: str,
    text: str,
    *,
    custom_include: str = "",
    custom_exclude: str = "",
) -> tuple[FilterDecision, bool]:
    """第一级确定性规则快筛，返回 (初步结论, needs_llm_review)。"""
    t = (title or "").strip()
    body = (text or "").strip()
    body_head = body[:6000]
    combined = f"{t}\n{body_head}"
    word_count = len(re.sub(r"\s+", "", body))

    # 1. 管理员自定义排除词优先硬拦截
    for term in _split_custom_terms(custom_exclude):
        if term in t or term in body_head[:1500]:
            return (
                FilterDecision(
                    keep=False,
                    relevance_score=5.0,
                    category="other",
                    filter_stage="rule",
                    filter_reason=f"命中自定义屏蔽词「{term}」",
                ),
                False,
            )

    # 2. 统计四大领域得分与命中标签
    cat_scores: dict[str, float] = {k: 0.0 for k in DOMAIN_KEYWORDS}
    matched_tags: list[tuple[float, str]] = []
    for cat, kws in DOMAIN_KEYWORDS.items():
        for kw, weight in kws:
            in_title = kw.lower() in t.lower()
            in_body = kw.lower() in body_head.lower()
            if in_title or in_body:
                gain = weight * (1.8 if in_title else 1.0)
                cat_scores[cat] += gain
                matched_tags.append((gain, kw))

    # 管理员自定义加分词
    custom_inc_hits = [term for term in _split_custom_terms(custom_include) if term in combined]
    if custom_inc_hits:
        cat_scores["spot_trading"] += 4.0 * len(custom_inc_hits)
        for term in custom_inc_hits:
            matched_tags.append((5.0, term))

    best_cat = max(cat_scores.items(), key=lambda kv: kv[1])[0]
    total_domain_score = sum(cat_scores.values())
    if total_domain_score <= 0:
        best_cat = "other"

    # 3. 量化/规则硬证据计数
    evidence_hits = sum(1 for pat in TECHNICAL_EVIDENCE_PATTERNS if pat.search(combined))

    # 4. 宣传/噪音检测
    title_exclude_hit: tuple[str, str] | None = None
    for kw, reason in HARD_EXCLUDE_TITLE_TERMS:
        if kw in t:
            title_exclude_hit = (kw, reason)
            break

    promo_score = 0.0
    promo_hits: list[str] = []
    for kw, w in SOFT_PROMO_BODY_TERMS:
        if kw in body_head:
            promo_score += w
            promo_hits.append(kw)

    provinces = extract_provinces(combined)
    tags_sorted: list[str] = []
    for _, kw in sorted(matched_tags, key=lambda x: -x[0]):
        if kw not in tags_sorted:
            tags_sorted.append(kw)
        if len(tags_sorted) >= 6:
            break
    summary, key_points = build_extractive_summary(t, body)

    # 5. 标题命中硬宣传词：除非同时具备极高专业密度+量化证据，否则直接淘汰
    if title_exclude_hit is not None:
        kw, label = title_exclude_hit
        if total_domain_score < 16.0 or evidence_hits < 2 or word_count < 600:
            return (
                FilterDecision(
                    keep=False,
                    relevance_score=min(35.0, round(total_domain_score * 1.5, 1)),
                    category=best_cat,
                    filter_stage="rule",
                    filter_reason=f"标题命中非技术/宣传特征「{kw}」（{label}）",
                    summary=summary,
                    provinces=provinces,
                    tags=tags_sorted,
                ),
                False,
            )

    # 6. 正文过短且无强专业命中（如空壳页/导航页/海报通知）
    if word_count < 120 and total_domain_score < 6.0:
        return (
            FilterDecision(
                keep=False,
                relevance_score=round(min(30.0, total_domain_score * 3.0), 1),
                category=best_cat,
                filter_stage="rule",
                filter_reason="有效正文过短且缺少功率预测/电力交易实质内容",
                summary=summary,
                provinces=provinces,
                tags=tags_sorted,
            ),
            False,
        )

    # 7. 完全不相关
    if total_domain_score < 4.0:
        return (
            FilterDecision(
                keep=False,
                relevance_score=round(min(35.0, total_domain_score * 6.0), 1),
                category="other",
                filter_stage="rule",
                filter_reason="未命中功率预测、电力交易、储能或市场规则关键词",
                summary=summary,
                provinces=provinces,
                tags=tags_sorted,
            ),
            False,
        )

    # 8. 软文浓度过高且缺少数据/规则硬证据 -> 直接淘汰
    if promo_score >= 6.5 and evidence_hits == 0 and total_domain_score < 14.0:
        return (
            FilterDecision(
                keep=False,
                relevance_score=28.0,
                category=best_cat,
                filter_stage="rule",
                filter_reason=f"公司宣传/活动软文特征明显（命中：{', '.join(promo_hits[:3])}）",
                summary=summary,
                provinces=provinces,
                tags=tags_sorted,
            ),
            False,
        )

    # 计算规则综合相关性分数 (0~100)
    raw_score = min(100.0, 38.0 + total_domain_score * 2.2 + evidence_hits * 7.0 - promo_score * 3.5)
    score = round(max(10.0, raw_score), 1)

    # 判定规则初筛结果与是否建议 LLM 二级精筛（灰区或全部放行文章用 LLM 提纯摘要）
    keep_by_rule = score >= 58.0
    needs_llm = True  # 对通过初筛及边界灰区文章均允许调用 LLM 做语义把关与结构化提纯
    reason = "" if keep_by_rule else f"规则相关度偏低（{score:.0f}分，宣传分 {promo_score:.1f}）"

    return (
        FilterDecision(
            keep=keep_by_rule,
            relevance_score=score,
            category=best_cat,
            filter_stage="rule",
            filter_reason=reason,
            summary=summary,
            key_points=key_points,
            provinces=provinces,
            tags=tags_sorted,
        ),
        needs_llm,
    )


def _coerce_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s):
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _sanitize_structured_payload(
    parsed: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """清洗并强约束 LLM 返回的三类半结构化台账，杜绝超长、缺项或无效枚举值。"""
    metrics: list[dict[str, Any]] = []
    seen_m: set[tuple[str, str, str, str, str]] = set()
    raw_metrics = parsed.get("metrics")
    if isinstance(raw_metrics, list):
        for item in raw_metrics:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("province") or "").strip()[:24]
            val_txt = str(
                item.get("value_text") if item.get("value_text") is not None else item.get("value") or ""
            ).strip()[:48]
            val_num = _coerce_float(item.get("value_num") if item.get("value_num") is not None else val_txt)
            if not val_txt and val_num is not None:
                val_txt = str(val_num)
            if not prov or not val_txt:
                continue
            m_type = str(item.get("metric_type") or "other").strip()
            if m_type not in METRIC_TYPE_LABELS:
                m_type = "other"
            m_label = str(item.get("metric_label") or "").strip()[:48] or METRIC_TYPE_LABELS[m_type]
            period = str(item.get("period") or "").strip()[:32]
            power_type = (str(item.get("power_type") or "").strip() or "全市场")[:24]
            unit = str(item.get("unit") or "").strip()[:24]
            evidence = str(item.get("evidence") or "").strip()[:240]
            sig = (prov, period, m_type, m_label, val_txt)
            if sig in seen_m:
                continue
            seen_m.add(sig)
            metrics.append(
                {
                    "province": prov,
                    "period": period,
                    "metric_type": m_type,
                    "metric_label": m_label,
                    "power_type": power_type,
                    "value_num": val_num,
                    "value_text": val_txt,
                    "unit": unit,
                    "evidence": evidence,
                }
            )
            if len(metrics) >= 8:
                break

    policies: list[dict[str, Any]] = []
    seen_p: set[tuple[str, str, str, str]] = set()
    raw_policies = parsed.get("policy_changes")
    if isinstance(raw_policies, list):
        for item in raw_policies:
            if not isinstance(item, dict):
                continue
            summary = str(item.get("change_summary") or "").strip()[:300]
            if not summary:
                continue
            prov = str(item.get("province") or "").strip()[:24] or "全国"
            policy_name = str(item.get("policy_name") or "").strip()[:100]
            effective_date = str(item.get("effective_date") or "").strip()[:32]
            dim = str(item.get("rule_dim") or "other").strip()
            if dim not in RULE_DIM_LABELS:
                dim = "other"
            impact = str(item.get("impact_target") or "").strip()[:80]
            evidence = str(item.get("evidence") or "").strip()[:240]
            sig = (prov, policy_name, dim, summary[:40])
            if sig in seen_p:
                continue
            seen_p.add(sig)
            policies.append(
                {
                    "province": prov,
                    "policy_name": policy_name,
                    "effective_date": effective_date,
                    "rule_dim": dim,
                    "change_summary": summary,
                    "impact_target": impact,
                    "evidence": evidence,
                }
            )
            if len(policies) >= 5:
                break

    drivers: list[dict[str, Any]] = []
    seen_d: set[tuple[str, str, str]] = set()
    raw_drivers = parsed.get("drivers")
    if isinstance(raw_drivers, list):
        for item in raw_drivers:
            if not isinstance(item, dict):
                continue
            meteo = str(item.get("meteo_factor") or "").strip()[:120]
            mech = str(item.get("market_mechanism") or "").strip()[:300]
            if not (meteo and mech):
                continue
            prov = str(item.get("province") or "").strip()[:24] or "全国"
            period = str(item.get("period") or "").strip()[:32]
            hint = str(item.get("strategy_hint") or "").strip()[:240]
            evidence = str(item.get("evidence") or "").strip()[:240]
            sig = (prov, period, meteo[:32])
            if sig in seen_d:
                continue
            seen_d.add(sig)
            drivers.append(
                {
                    "province": prov,
                    "period": period,
                    "meteo_factor": meteo,
                    "market_mechanism": mech,
                    "strategy_hint": hint,
                    "evidence": evidence,
                }
            )
            if len(drivers) >= 4:
                break

    return metrics, policies, drivers


async def evaluate_article(
    title: str,
    text: str,
    *,
    source_name: str = "",
    use_llm: bool = True,
    custom_include: str = "",
    custom_exclude: str = "",
) -> FilterDecision:
    """两级过滤主入口：先规则快筛，必要时调用 OpenAI 兼容 LLM 语义精筛并同步输出半结构化台账。"""
    rule_res, needs_llm = evaluate_by_rules(
        title,
        text,
        custom_include=custom_include,
        custom_exclude=custom_exclude,
    )
    if not needs_llm or not use_llm:
        return rule_res

    try:
        from ..stations import llm_client

        cfg = llm_client.get_llm_config()
        if not cfg.get("configured"):
            return rule_res

        excerpt = (text or "").strip()
        if len(excerpt) > 6000:
            # 保留开头 + 中段 + 结尾，兼顾核心结论、数据表与软文识别
            excerpt = excerpt[:4000] + "\n...\n" + excerpt[-1800:]

        user_payload = json.dumps(
            {
                "source": source_name,
                "title": (title or "").strip(),
                "rule_hint": {
                    "rule_score": rule_res.relevance_score,
                    "rule_category": rule_res.category,
                    "rule_tags": rule_res.tags,
                },
                "content": excerpt,
            },
            ensure_ascii=False,
        )
        parsed, _usage = await llm_client.chat_json(
            _LLM_SYSTEM_PROMPT,
            user_payload,
            temperature=0.0,
            max_tokens=4096,
            timeout=75.0,
        )
        if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
            parsed = parsed[0]
        if not isinstance(parsed, dict):
            return rule_res

        keep = bool(parsed.get("keep"))
        try:
            score = max(0.0, min(100.0, float(parsed.get("relevance_score", rule_res.relevance_score))))
        except (TypeError, ValueError):
            score = rule_res.relevance_score
        if score < 55.0:
            keep = False

        cat = str(parsed.get("category") or rule_res.category).strip()
        if cat not in VALID_CATEGORIES:
            cat = rule_res.category

        reject_reason = str(parsed.get("reject_reason") or "").strip()[:280]
        if not keep and not reject_reason:
            reject_reason = "AI 判定为非技术/非政策或公司宣传内容"

        summary = str(parsed.get("summary") or "").strip()[:1000] or rule_res.summary
        raw_kp = parsed.get("key_points")
        key_points = (
            [str(x).strip()[:200] for x in raw_kp if str(x).strip()][:6]
            if isinstance(raw_kp, list)
            else rule_res.key_points
        )
        raw_prov = parsed.get("provinces")
        provinces = (
            [str(x).strip()[:16] for x in raw_prov if str(x).strip()][:6]
            if isinstance(raw_prov, list) and raw_prov
            else rule_res.provinces
        )
        raw_tags = parsed.get("tags")
        tags = (
            [str(x).strip()[:32] for x in raw_tags if str(x).strip()][:8]
            if isinstance(raw_tags, list) and raw_tags
            else rule_res.tags
        )

        if keep:
            metrics, policy_changes, drivers = _sanitize_structured_payload(parsed)
        else:
            metrics, policy_changes, drivers = [], [], []

        return FilterDecision(
            keep=keep,
            relevance_score=round(score, 1),
            category=cat,
            filter_stage="llm",
            filter_reason="" if keep else reject_reason,
            summary=summary,
            key_points=key_points or rule_res.key_points,
            provinces=provinces,
            tags=tags,
            metrics=metrics,
            policy_changes=policy_changes,
            drivers=drivers,
            llm_model=str(cfg.get("model") or ""),
            llm_called=True,
        )
    except Exception as exc:
        log.warning("LLM 过滤降级为规则模式 (%s): %s", (title or "")[:40], exc)
        return rule_res


async def extract_structured_only(
    title: str,
    text: str,
    *,
    source_name: str = "",
) -> dict[str, Any]:
    """对已入库文章单独执行半结构化三类台账抽取（不改动文章收录状态与人工批注）。"""
    from ..stations import llm_client

    cfg = llm_client.get_llm_config()
    if not cfg.get("configured"):
        return {
            "metrics": [],
            "policy_changes": [],
            "drivers": [],
            "llm_called": False,
            "llm_model": "",
            "error": "未配置 LLM 模型",
        }

    raw_text = (text or "").strip()
    attempts = [
        (raw_text[:4200] + "\n...\n" + raw_text[-2000:] if len(raw_text) > 6500 else raw_text, 4096),
        (raw_text[:3200], 6000),
    ]
    last_err = ""
    for idx, (excerpt, max_tok) in enumerate(attempts):
        user_payload = json.dumps(
            {
                "source": source_name,
                "title": (title or "").strip(),
                "content": excerpt,
            },
            ensure_ascii=False,
        )
        try:
            parsed, _usage = await llm_client.chat_json(
                _LLM_EXTRACT_ONLY_PROMPT,
                user_payload,
                temperature=0.0,
                max_tokens=max_tok,
                timeout=75.0,
            )
            if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
                parsed = parsed[0]
            if not isinstance(parsed, dict):
                last_err = "LLM 返回非 JSON 对象"
                if idx == 0:
                    continue
                break
            metrics, policy_changes, drivers = _sanitize_structured_payload(parsed)
            return {
                "metrics": metrics,
                "policy_changes": policy_changes,
                "drivers": drivers,
                "llm_called": True,
                "llm_model": str(cfg.get("model") or ""),
                "error": "",
            }
        except Exception as exc:
            last_err = str(exc)
            if idx == 0:
                log.info("结构化补抽首次异常，扩大输出预算重试 (%s): %s", (title or "")[:40], exc)
                continue
            log.warning("结构化补抽失败 (%s): %s", (title or "")[:40], exc)

    return {
        "metrics": [],
        "policy_changes": [],
        "drivers": [],
        "llm_called": False,
        "llm_model": str(cfg.get("model") or ""),
        "error": last_err or "抽取失败",
    }
