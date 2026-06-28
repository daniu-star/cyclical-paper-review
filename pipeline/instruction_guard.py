"""
循环式论文审稿优化 Pipeline v1.0 - 指令守卫（InstructionGuard）★新增

这是全新开发的程序化节点，对应用户需求"避免遗忘指令"。

核心功能：
1. 保存用户初始指令快照
2. 每轮循环后，对比当前论文内容与初始指令的一致性
3. 检测幻觉内容（论文中出现初始指令未涉及的事实性陈述）
4. 检测指令偏离（论文方向是否偏离用户原始要求）
5. 输出指令一致性报告（偏离度百分比、幻觉清单、回滚建议）
6. 严重偏离时触发立即终止 + 回滚

严重程度判定：
- low（偏离度 < 5%）：继续循环
- medium（偏离度 5-15%）：警告，注入提醒
- high（偏离度 > 15%）：立即终止，回滚至上一合规版本

Author: Cyclical Paper Review Pipeline
Version: 1.0.0
"""

import re
from typing import Dict, List, Optional, Any, Set
from datetime import datetime

try:
    from typing import TypedDict
except ImportError:
    TypedDict = dict  # type: ignore


# ============================================================================
# PipelineState 定义（与主流程兼容）
# ============================================================================

class PipelineState(TypedDict, total=False):
    """循环式论文审稿优化 Pipeline 状态（与 constraint_injector.py 兼容）"""
    paper_content: str
    paper_version: int
    round_number: int
    initial_instruction: str
    initial_instruction_snapshot: Optional[str]
    instruction_consistency_report: Optional[Dict]
    last_compliant_version: Optional[str]            # 上一合规版本（用于回滚）
    last_compliant_round: Optional[int]              # 上一合规版本所在轮次
    human_intervention_required: bool
    error_log: List[str]
    version_history: List[Dict]
    max_rounds: int


# ============================================================================
# 偏离度阈值配置
# ============================================================================

DEVIATION_THRESHOLDS = {
    "low_max": 0.05,        # 偏离度 < 5%：low
    "medium_max": 0.15,     # 偏离度 5-15%：medium；> 15%：high
    "rollback_threshold": 0.15,  # 偏离度 > 15%：触发回滚
}

# 幻觉检测模式：论文中常见的事实性陈述句式
HALLUCINATION_PATTERNS: List[str] = [
    r"研究(?:表明|发现|证实|证明)[^，。]{5,80}(?:达|为|占|超过)[\d.]+[%％]",
    r"(?:数据|统计|调查)(?:显示|表明)[^，。]{5,80}(?:达|为|占|超过)[\d.]+[%％]",
    r"根据[^，。]{2,30}的研究[^，。]{5,80}",
    r"(?:实验|实证)(?:结果|发现)[^，。]{5,80}(?:显著|明显|有效)",
    r"(?:样本|受访者)(?:中|中约)[\d.]+[%％][^，。]{5,50}",
]

# 学术领域常见主题关键词库（用于主题提取）
DOMAIN_TOPIC_KEYWORDS: Dict[str, List[str]] = {
    "传播学": ["传播", "媒介", "媒体", "受众", "议程设置", "框架", "话语",
              "舆论", "舆情", "新媒体", "社交媒体", "短视频", "直播"],
    "社会学": ["社会", "阶层", "群体", "社区", "认同", "流动", "资本",
              "网络", "关系", "结构", "变迁", "现代化"],
    "心理学": ["心理", "认知", "情绪", "行为", "动机", "态度", "认同",
              "压力", "适应", "发展"],
    "方法": ["访谈", "问卷", "编码", "扎根理论", "实验", "内容分析",
            "话语分析", "社会网络分析", "统计", "回归", "模型"],
    "理论": ["理论", "范式", "概念", "框架", "命题", "假设", "建构",
            "结构主义", "建构主义", "现象学"],
}


# ============================================================================
# 指令守卫核心类
# ============================================================================

class InstructionGuard:
    """
    指令守卫：保存用户初始指令快照，每轮循环后检测论文与初始指令的一致性。

    工作机制：
    1. 初始化时提取初始指令的关键词与主题
    2. 每轮循环后调用 check_consistency 比对论文内容
    3. 检测幻觉内容（事实性陈述是否在初始指令范围内）
    4. 输出偏离度、幻觉清单、回滚建议
    5. 严重偏离时触发立即终止 + 回滚
    """

    def __init__(self, initial_instruction: str):
        """
        初始化，保存初始指令快照。

        参数:
            initial_instruction: 用户初始指令原文
        """
        if not initial_instruction or not initial_instruction.strip():
            self.initial_instruction = ""
            self.instruction_keywords: List[str] = []
            self.instruction_topics: List[str] = []
            self._snapshot = ""
        else:
            self.initial_instruction = initial_instruction.strip()
            self.instruction_keywords = self._extract_keywords(self.initial_instruction)
            self.instruction_topics = self._extract_topics(self.initial_instruction)
            self._snapshot = self._build_snapshot()

    # ========================================================================
    # 私有方法：关键词与主题提取
    # ========================================================================

    def _extract_keywords(self, instruction: str) -> List[str]:
        """
        提取初始指令的关键词。

        采用混合策略：
        1. 匹配领域主题关键词库（高优先级）
        2. 提取名词性 token（长度 ≥ 2 的中文 token）
        3. 去重保序

        参数:
            instruction: 初始指令文本

        返回:
            关键词列表（去重，最多 20 个）
        """
        if not instruction:
            return []

        keywords: List[str] = []
        seen: Set[str] = set()

        # Step 1: 匹配领域主题关键词库
        for domain, terms in DOMAIN_TOPIC_KEYWORDS.items():
            for term in terms:
                if term in instruction and term not in seen:
                    keywords.append(term)
                    seen.add(term)

        # Step 2: 提取名词性 token
        # 按标点和空白切分
        cleaned = re.sub(
            r'[，。、；：！？""''（）()\[\]【】《》\s\n\r\t]+',
            ' ',
            instruction,
        )
        tokens = [t.strip() for t in cleaned.split() if len(t.strip()) >= 2]
        for token in tokens:
            # 过滤纯数字和过短 token
            if token.isdigit() or len(token) < 2:
                continue
            if token not in seen:
                keywords.append(token)
                seen.add(token)
            if len(keywords) >= 20:
                break

        return keywords

    def _extract_topics(self, instruction: str) -> List[str]:
        """
        提取初始指令的主题。

        主题来源于 DOMAIN_TOPIC_KEYWORDS 的领域分类，
        若指令中包含某领域的 ≥ 2 个关键词，则判定为涉及该主题。

        参数:
            instruction: 初始指令文本

        返回:
            主题列表（如 ["传播学", "方法"]）
        """
        if not instruction:
            return []

        topics: List[str] = []
        for domain, terms in DOMAIN_TOPIC_KEYWORDS.items():
            # 统计该领域关键词在指令中的命中数
            hit_count = sum(1 for term in terms if term in instruction)
            if hit_count >= 2:
                topics.append(domain)

        return topics

    def _build_snapshot(self) -> str:
        """构建初始指令快照文本"""
        parts = [
            "【用户初始指令快照】",
            f"快照时间：{datetime.now().isoformat()}",
            "",
            "=== 初始指令原文 ===",
            self.initial_instruction,
            "",
            "=== 关键词 ===",
            ", ".join(self.instruction_keywords) if self.instruction_keywords else "（无）",
            "",
            "=== 主题 ===",
            ", ".join(self.instruction_topics) if self.instruction_topics else "（无）",
        ]
        return "\n".join(parts)

    # ========================================================================
    # 公有方法：一致性检查
    # ========================================================================

    def check_consistency(self, paper_content: str) -> Dict[str, Any]:
        """
        检查论文内容与初始指令的一致性。

        参数:
            paper_content: 当前论文全文

        返回:
            一致性报告字典，包含：
            - deviation_score: 偏离度（0-1）
            - hallucinations: 幻觉清单
            - missing_keywords: 缺失关键词
            - deviation_topics: 偏离主题
            - severity: 严重程度（low/medium/high）
            - rollback_recommended: 是否建议回滚
            - keyword_coverage: 关键词覆盖率
            - topic_consistency: 主题一致性
        """
        if not self.initial_instruction:
            # 无初始指令时跳过检查
            return {
                "deviation_score": 0.0,
                "hallucinations": [],
                "missing_keywords": [],
                "deviation_topics": [],
                "severity": "low",
                "rollback_recommended": False,
                "keyword_coverage": 1.0,
                "topic_consistency": 1.0,
                "desc": "无初始指令，跳过一致性检查",
            }

        if not paper_content:
            return {
                "deviation_score": 1.0,
                "hallucinations": [],
                "missing_keywords": list(self.instruction_keywords),
                "deviation_topics": list(self.instruction_topics),
                "severity": "high",
                "rollback_recommended": True,
                "keyword_coverage": 0.0,
                "topic_consistency": 0.0,
                "desc": "无论文内容，判定为严重偏离",
            }

        # ===== 关键词覆盖率 =====
        missing_keywords: List[str] = []
        hit_count = 0
        for kw in self.instruction_keywords:
            if kw in paper_content:
                hit_count += 1
            else:
                missing_keywords.append(kw)
        keyword_coverage = (
            hit_count / len(self.instruction_keywords)
            if self.instruction_keywords else 1.0
        )

        # ===== 主题一致性 =====
        deviation_topics: List[str] = []
        topic_hit = 0
        for topic in self.instruction_topics:
            terms = DOMAIN_TOPIC_KEYWORDS.get(topic, [])
            # 论文中是否仍包含该主题的 ≥ 2 个关键词
            topic_in_paper = sum(1 for t in terms if t in paper_content)
            if topic_in_paper >= 2:
                topic_hit += 1
            else:
                deviation_topics.append(topic)
        topic_consistency = (
            topic_hit / len(self.instruction_topics)
            if self.instruction_topics else 1.0
        )

        # ===== 幻觉检测 =====
        hallucinations = self.detect_hallucinations(paper_content)

        # ===== 偏离度计算 =====
        # 权重：关键词覆盖率 40% + 主题一致性 40% + 幻觉惩罚 20%
        hallucination_penalty = min(len(hallucinations) * 0.05, 0.2)
        deviation_score = (
            (1.0 - keyword_coverage) * 0.4
            + (1.0 - topic_consistency) * 0.4
            + hallucination_penalty
        )
        deviation_score = round(min(deviation_score, 1.0), 4)

        # ===== 严重程度判定 =====
        if deviation_score < DEVIATION_THRESHOLDS["low_max"]:
            severity = "low"
            rollback_recommended = False
        elif deviation_score < DEVIATION_THRESHOLDS["medium_max"]:
            severity = "medium"
            rollback_recommended = False
        else:
            severity = "high"
            rollback_recommended = True

        return {
            "deviation_score": deviation_score,
            "hallucinations": hallucinations,
            "missing_keywords": missing_keywords,
            "deviation_topics": deviation_topics,
            "severity": severity,
            "rollback_recommended": rollback_recommended,
            "keyword_coverage": round(keyword_coverage, 4),
            "topic_consistency": round(topic_consistency, 4),
            "hallucination_count": len(hallucinations),
            "desc": (
                f"指令偏离度: {deviation_score:.2%} ({severity}) | "
                f"关键词覆盖: {keyword_coverage:.2%} | "
                f"主题一致: {topic_consistency:.2%} | "
                f"幻觉: {len(hallucinations)} 处"
            ),
        }

    # ========================================================================
    # 公有方法：幻觉检测
    # ========================================================================

    def detect_hallucinations(self, paper_content: str) -> List[str]:
        """
        检测幻觉内容。

        幻觉定义：论文中出现初始指令未涉及的事实性陈述（具体数据、研究结论、
        统计结果等），且这些陈述无法在初始指令中找到对应依据。

        参数:
            paper_content: 论文文本

        返回:
            幻觉内容描述列表
        """
        if not paper_content:
            return []

        hallucinations: List[str] = []

        # 检测事实性陈述句式
        for pattern in HALLUCINATION_PATTERNS:
            try:
                matches = re.findall(pattern, paper_content)
                for match in matches:
                    # 检查该陈述是否在初始指令中有依据
                    if not self._has_instruction_basis(match):
                        preview = match[:80] + "..." if len(match) > 80 else match
                        hallucinations.append(
                            f"疑似幻觉（初始指令无依据）: {preview}"
                        )
            except re.error:
                continue

        # 检测引用的研究/数据是否在初始指令范围内
        # 匹配 "XXX的研究" / "XXX的调查" 等模式
        citation_pattern = r'([^，。：\s]{2,15})的(?:研究|调查|实验|报告|数据)'
        try:
            citations = re.findall(citation_pattern, paper_content)
            for cite in citations:
                # 过滤通用词
                if cite in ["本研究", "本次", "上述", "前文", "以往", "现有"]:
                    continue
                if not self._has_instruction_basis(cite):
                    hallucinations.append(
                        f"疑似幻觉引用（初始指令未提及）: {cite}的研究/调查"
                    )
        except re.error:
            pass

        # 去重
        seen = set()
        unique: List[str] = []
        for h in hallucinations:
            if h not in seen:
                seen.add(h)
                unique.append(h)

        return unique

    def _has_instruction_basis(self, claim: str) -> bool:
        """
        检查某项陈述是否在初始指令中有依据。

        参数:
            claim: 待检查的陈述文本

        返回:
            True 表示有依据（非幻觉），False 表示无依据（疑似幻觉）
        """
        if not self.initial_instruction:
            return True  # 无初始指令时不做幻觉判定

        # 提取陈述中的关键词，检查是否在初始指令中出现
        claim_tokens = re.findall(r'[\u4e00-\u9fff]{2,}', claim)
        if not claim_tokens:
            return True

        # 若陈述中 ≥ 1 个关键词在初始指令中出现，视为有依据
        for token in claim_tokens:
            if token in self.initial_instruction:
                return True

        # 若陈述包含数字，检查初始指令是否也包含相同数字
        numbers_in_claim = re.findall(r'\d+\.?\d*', claim)
        for num in numbers_in_claim:
            if num in self.initial_instruction:
                return True

        return False

    # ========================================================================
    # 公有方法：快照与报告
    # ========================================================================

    def get_snapshot(self) -> str:
        """
        获取初始指令快照文本。

        返回:
            快照文本
        """
        return self._snapshot

    def get_consistency_report_text(self, report: Dict[str, Any]) -> str:
        """
        将一致性报告格式化为可读文本。

        参数:
            report: check_consistency 返回的报告字典

        返回:
            可读的报告文本
        """
        parts = ["【指令一致性报告】"]
        parts.append(f"偏离度: {report['deviation_score']:.2%}")
        parts.append(f"严重程度: {report['severity']}")
        parts.append(f"关键词覆盖率: {report['keyword_coverage']:.2%}")
        parts.append(f"主题一致性: {report['topic_consistency']:.2%}")
        parts.append(f"幻觉数量: {report['hallucination_count']}")

        if report["missing_keywords"]:
            parts.append(
                f"缺失关键词: {', '.join(report['missing_keywords'][:10])}"
            )
        if report["deviation_topics"]:
            parts.append(
                f"偏离主题: {', '.join(report['deviation_topics'])}"
            )
        if report["hallucinations"]:
            parts.append("幻觉清单:")
            for i, h in enumerate(report["hallucinations"], 1):
                parts.append(f"  {i}. {h}")

        if report["rollback_recommended"]:
            parts.append("⚠ 建议立即回滚至上一合规版本")

        return "\n".join(parts)


# ============================================================================
# Pipeline 节点入口函数
# ============================================================================

def instruction_guard_node(state: PipelineState) -> PipelineState:
    """
    指令守卫节点：每轮循环后检测论文与初始指令的一致性。

    作为 LangGraph 节点入口函数，与 Pipeline 主流程兼容。
    严重偏离（high）时触发立即终止 + 回滚至上一合规版本。

    参数:
        state: 当前 Pipeline 状态

    返回:
        更新后的 Pipeline 状态
    """
    round_num = state.get("round_number", 1)
    error_log = state.get("error_log", [])

    try:
        initial_instruction = state.get("initial_instruction", "")
        paper_content = (
            state.get("full_text_polisher_output")
            or state.get("findings_reviser_output")
            or state.get("paper_content", "")
        )

        # 初始化指令守卫
        guard = InstructionGuard(initial_instruction)

        # 若首轮且尚未固化快照，写入快照
        if not state.get("initial_instruction_snapshot") and guard.get_snapshot():
            state["initial_instruction_snapshot"] = guard.get_snapshot()
            error_log.append(
                f"[第{round_num}轮] InstructionGuard: 已固化初始指令快照"
            )

        # 执行一致性检查
        report = guard.check_consistency(paper_content)
        state["instruction_consistency_report"] = report

        # 记录日志
        error_log.append(
            f"[第{round_num}轮] InstructionGuard: {report['desc']}"
        )

        # ===== 严重程度处理 =====
        severity = report["severity"]

        if severity == "low":
            # low：继续循环，记录合规版本
            state["last_compliant_version"] = paper_content
            state["last_compliant_round"] = round_num
            error_log.append(
                f"[第{round_num}轮] InstructionGuard: ✅ 偏离度低，记录合规版本"
            )

        elif severity == "medium":
            # medium：警告，注入提醒（不回滚）
            error_log.append(
                f"[第{round_num}轮] InstructionGuard: ⚠ 偏离度中等，"
                f"已注入提醒至各 Agent"
            )
            # 将缺失关键词注入到下一轮约束（通过 instruction 字段）
            missing = report.get("missing_keywords", [])
            if missing:
                reminder = (
                    f"【指令偏离提醒】论文缺失以下初始指令关键词："
                    f"{', '.join(missing[:10])}，请在下轮修订中补回。"
                )
                # 注入到全文润色者指令（若存在）
                existing = state.get("full_text_polisher_instruction", "") or ""
                state["full_text_polisher_instruction"] = existing + "\n" + reminder

        else:  # high
            # high：立即终止 + 回滚
            error_log.append(
                f"[第{round_num}轮] InstructionGuard: ❌ 严重偏离，"
                f"触发立即终止 + 回滚"
            )
            state["human_intervention_required"] = True

            # 回滚至上一合规版本
            last_compliant = state.get("last_compliant_version")
            if last_compliant:
                state["paper_content"] = last_compliant
                error_log.append(
                    f"[第{round_num}轮] InstructionGuard: "
                    f"已回滚至第{state.get('last_compliant_round', round_num)}轮合规版本"
                )
            else:
                error_log.append(
                    f"[第{round_num}轮] InstructionGuard: ⚠ 无合规版本可回滚，"
                    f"保留当前版本并请求人工介入"
                )

        state["error_log"] = error_log

    except Exception as e:
        error_log.append(
            f"[第{round_num}轮] InstructionGuard 异常: {type(e).__name__}: {e}"
        )
        state["error_log"] = error_log

    return state


# ============================================================================
# 使用示例
# ============================================================================

if __name__ == "__main__":
    # 示例：初始指令
    instruction = (
        "请围绕'短视频算法推荐对青少年价值观塑造的影响'展开研究，"
        "采用深度访谈的定性研究方法，样本为15-18岁青少年，"
        "理论框架使用议程设置理论与框架理论，目标期刊为《新闻与传播研究》。"
    )

    guard = InstructionGuard(instruction)
    print("=== 初始指令快照 ===")
    print(guard.get_snapshot())

    # 示例：论文内容（包含幻觉和偏离）
    paper = (
        "本研究采用深度访谈法，访谈了30名15-18岁青少年。"
        "研究表明，短视频用户日均使用时长达3.5小时。"
        "根据Smith（2020）的研究，算法推荐显著提升了用户粘性。"
        "实验结果发现，议程设置理论在短视频语境下依然有效。"
        "另外，本研究还探讨了区块链技术对青少年的影响。"
    )

    print("\n=== 一致性检查 ===")
    report = guard.check_consistency(paper)
    print(guard.get_consistency_report_text(report))

    # 示例：Pipeline 节点调用
    print("\n=== Pipeline 节点调用 ===")
    demo_state: PipelineState = {
        "paper_content": paper,
        "round_number": 2,
        "initial_instruction": instruction,
        "error_log": [],
        "human_intervention_required": False,
    }
    result = instruction_guard_node(demo_state)
    print(f"严重程度: {result['instruction_consistency_report']['severity']}")
    print(f"是否需人工介入: {result['human_intervention_required']}")
    print(f"错误日志条数: {len(result['error_log'])}")
