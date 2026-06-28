"""
循环式论文审稿优化 Pipeline v1.0 - 约束注入器（ConstraintInjector）

在每轮循环开始时，从 config.py 读取风格约束，注入到各 Agent 的 instruction 字段。
同时注入用户初始指令快照（防止多轮后遗忘）、上一轮违规记录、评分反馈、共享学习档案。

v1.0 核心新增（相对于 cyclical-paper-generation 的 constraint_injector_node）：
- ★新增：注入用户初始指令快照（initial_instruction_snapshot），防止多轮循环后遗忘
- 适配 7 Agent 架构（external_reviewer / abstract_reviser / introduction_reviser /
  literature_review_reviser / findings_reviser / literature_auditor / full_text_polisher）
- 注入上一轮 style_violations 与 review_feedback
- 注入共享学习档案（用户风格偏好）
- 完整 error_log 记录

Author: Cyclical Paper Review Pipeline
Version: 1.0.0
"""

from typing import TypedDict, List, Dict, Optional, Any
from datetime import datetime


# ============================================================================
# PipelineState 定义（与 cyclical-paper-review 主流程兼容）
# ============================================================================

class PipelineState(TypedDict, total=False):
    """循环式论文审稿优化 Pipeline 状态定义"""

    # ========== 论文状态 ==========
    paper_content: str                              # 当前论文全文
    paper_version: int                              # 版本号
    paper_title: str                                # 当前标题
    round_number: int                               # 当前循环轮次

    # ========== 用户初始指令（★v1.0新增） ==========
    initial_instruction: str                        # 用户初始指令原文
    initial_instruction_snapshot: Optional[str]     # 初始指令快照（首轮固化，防遗忘）

    # ========== 7 Agent 输出/指令 ==========
    external_reviewer_output: Optional[str]
    external_reviewer_instruction: Optional[str]
    abstract_reviser_output: Optional[str]
    abstract_reviser_instruction: Optional[str]
    introduction_reviser_output: Optional[str]
    introduction_reviser_instruction: Optional[str]
    literature_review_reviser_output: Optional[str]
    literature_review_reviser_instruction: Optional[str]
    findings_reviser_output: Optional[str]
    findings_reviser_instruction: Optional[str]
    literature_auditor_output: Optional[str]
    literature_auditor_instruction: Optional[str]
    full_text_polisher_output: Optional[str]
    full_text_polisher_instruction: Optional[str]

    # ========== 风格约束与违规 ==========
    style_violations: List[str]                     # 上一轮风格违规记录
    active_constraints: Optional[Dict]              # 当前活跃的风格约束
    review_feedback: Optional[Dict]                 # 上一轮评审反馈
    instruction_consistency_report: Optional[Dict]  # 指令一致性报告

    # ========== 共享学习档案 ==========
    user_style_profile: Optional[Dict]              # 用户风格偏好档案
    shared_learning_update: Optional[Dict]          # 共享学习更新

    # ========== 评审状态 ==========
    review_report: Optional[str]
    review_score: Optional[int]
    review_pass: Optional[bool]
    dimension_scores: Optional[Dict[str, int]]
    score_history: List[int]

    # ========== 循环控制 ==========
    max_rounds: int
    pass_threshold: int
    frozen_sections: List[str]
    section_states: Dict[str, Dict]
    human_intervention_required: bool

    # ========== 元信息 ==========
    research_type: str
    journal_style: str
    error_log: List[str]
    version_history: List[Dict]
    pipeline_start_time: Optional[str]


# ============================================================================
# 7 Agent 名称常量
# ============================================================================

AGENT_NAMES = [
    "external_reviewer",
    "abstract_reviser",
    "introduction_reviser",
    "literature_review_reviser",
    "findings_reviser",
    "literature_auditor",
    "full_text_polisher",
]

# Agent 中文名映射（用于日志可读性）
AGENT_CN_NAMES = {
    "external_reviewer": "外审专家",
    "abstract_reviser": "摘要修改者",
    "introduction_reviser": "引言修改者",
    "literature_review_reviser": "研究综述修改者",
    "findings_reviser": "研究发现修改者",
    "literature_auditor": "文献审计者",
    "full_text_polisher": "全文润色者",
}


# ============================================================================
# v1.1 新增：正向声音范本（VOICE_SAMPLES）——基于真实CSSCI核刊论文
# 核心策略：声音优先、规则兜底——先内化目标文风，再遵守禁止规则
# ============================================================================

VOICE_SAMPLES: Dict[str, List[str]] = {
    "computational": [
        '作为"集体注意力的授权管理者"，新闻媒体长期承担着可见性创建与管理的功能，协调和影响的范围涵盖事件、人物、群体及各类辩论、争议、叙事。正如马特·卡尔森所言，可见性作为新闻机构与公众互动的属性，是新闻机构的常态价值目标，也是其合法性与生命力的重要来源。换言之，对新闻媒体而言，可见性的创建与管理不仅是静态功能，更是动态追求，新闻机构由此构筑权威与社会信任。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
        '学界虽已关注到算法作为"转义者"对可见性的再赋，但对推荐算法在削弱新闻机构可见性控制的同时、又将其置于可见性管理之下的机制，仍缺乏细致的实证检验。这一问题关涉智媒时代新闻传播的公共性与公正性，亟须探索可行的可见性管理之策。基于此，论文通过虚拟代理测试驱动的算法审计，回应以下核心问题：算法平台如何塑造新闻机构的可见性？这一机制在何种情境与因素作用下会出现弹性变化？（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
        '二者共同的局限在于，无法解释可见性如何随着情境变化和时间推移而诞生、演变或消亡。也就是说，关于情境与过程的研究视角相对缺乏。作为可见性研究的代表性人物，布里根蒂在理论化"可见性"时，先以制度为其定位，将其界定为"或多或少固定的互动模式"，并强调其"高度依赖情境及社会、技术、政治的复杂安排"，突显其动态性和情境化特点。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
    ],
    "qualitative": [
        '数据是一种权力，谁拥有了数据，谁就掌握了权力。站在劳动技术控制的视角，本文聚焦N企业的算法实验与中央大脑系统，研究算法系统的前端数据采集与末端指令执行的人类劳动过程。在算法实验中，作为幽灵劳动的"人类工蜂"，与物联传感器类的"机器工蜂"，展开大规模的数据采集，补足人工智能的"最后一公里"。技术升级并未带来人的解放，反而出现电子圆形监狱式的全景监控，引发"技术升级"与"劳动降级"的悖论。从"铁锹实验"到"算法实验"，算法成为控制王座上的"蜂王"，人则沦为算法系统抽象化的"工蜂"性工具人。（刘战伟，《"蜂王"统令"工蜂"》）',
        '三大日系便利店巨头7-11、全家、罗森，在中国开出2000家店，分别用了15年、16年和23年，N企业只用了3年。有人提问："N企业和7－11有什么区别？"其答复："表面上看，我们是一家连锁便利店，其实我们是一家数据科技公司。"迥异于传统便利店，N企业依托人工贴拍信息采集员、监控摄像头与智能传感器大规模采集数据，训练算法模型，开展了一项让中央大脑全面接管人类决策的算法实验，引发了人与技术的劳动控制冲突。（刘战伟，《"蜂王"统令"工蜂"》）',
        '我们不禁要反思追问，中央大脑的人工智能算法系统是否能够脱离人类劳动？算法技术为何经常错漏百出，不仅没能解放人，反而给人带来更严密的技术控制？当人成为中央大脑算法系统的人肉义肢时，人的主体性尊严在哪里？从个案上升至公共议题：上述问题不仅仅是N企业面对的困境，更是人工智能时代人与技术关系的核心命题。（刘战伟，《"蜂王"统令"工蜂"》）',
    ],
    "digital_sociology": [
        '数字化、智能化技术深度嵌入社会，使社会技术系统内的知识流转与传播网络更加复杂。已有研究多关注平台、技术在知识传播中的中介作用，忽视了人类在知识传播网络中的知识转译和传播功能。通过参与式观察和访谈，本研究以医疗职业陪诊师在医疗健康系统的知识中介和转译实践为切入点进一步拓展了相关讨论。研究发现，陪诊师在摆渡患者疾患经验和医疗专业知识、医疗组织系统的隐性知识，以及数字医疗技术系统知识中扮演"知识专家""知识领航人"和"知识修补师"的角色。他们通过对医疗系统相关知识的中介和转译，成为嵌入医疗健康系统的人类补丁。（雷紫雯，《"知识摆渡人"》）',
        '在老龄化加剧、独居人群增多、异地就医需求增大等背景下，社会对陪诊服务的需求不断攀升，"陪诊师"这一新兴职业应运而生。当前社会层面对职业陪诊师的讨论主要聚焦老龄社会背景下，陪诊师扮演"临时家人""孤独就诊的帮手"等情感劳动方面的角色，而忽视了陪诊师事实上承担着复杂医疗健康系统与普通个体病患间的"知识中介"角色。（雷紫雯，《"知识摆渡人"》）',
        '迥异于传播学过往对知识的研究主要强调大众媒体和社交媒体等在知识传播与扩散方面的影响，本研究则"回归人类"，从知识传播与中介的角度切入，通过对职业陪诊师工作的田野观察与深度访谈，探究陪诊师如何中介和转译医疗健康领域的相关知识，以及他们如何通过"摆渡知识"的陪诊实践嵌入医疗健康系统，发挥认知层面的知识桥接与补足作用。（雷紫雯，《"知识摆渡人"》）',
    ],
    "quantitative": [
        '作为"集体注意力的授权管理者"，新闻媒体长期承担着可见性创建与管理的功能，协调和影响的范围涵盖事件、人物、群体及各类辩论、争议、叙事。正如马特·卡尔森所言，可见性作为新闻机构与公众互动的属性，是新闻机构的常态价值目标，也是其合法性与生命力的重要来源。换言之，对新闻媒体而言，可见性的创建与管理不仅是静态功能，更是动态追求，新闻机构由此构筑权威与社会信任。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
        '学界虽已关注到算法作为"转义者"对可见性的再赋，但对推荐算法在削弱新闻机构可见性控制的同时、又将其置于可见性管理之下的机制，仍缺乏细致的实证检验。这一问题关涉智媒时代新闻传播的公共性与公正性，亟须探索可行的可见性管理之策。基于此，论文通过虚拟代理测试驱动的算法审计，回应以下核心问题：算法平台如何塑造新闻机构的可见性？这一机制在何种情境与因素作用下会出现弹性变化？（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
    ],
    "mixed": [
        '数据是一种权力，谁拥有了数据，谁就掌握了权力。站在劳动技术控制的视角，本文聚焦N企业的算法实验与中央大脑系统，研究算法系统的前端数据采集与末端指令执行的人类劳动过程。技术升级并未带来人的解放，反而出现电子圆形监狱式的全景监控，引发"技术升级"与"劳动降级"的悖论。（刘战伟，《"蜂王"统令"工蜂"》）',
        '作为"集体注意力的授权管理者"，新闻媒体长期承担着可见性创建与管理的功能。学界虽已关注到算法作为"转义者"对可见性的再赋，但对推荐算法在削弱新闻机构可见性控制的同时、又将其置于可见性管理之下的机制，仍缺乏细致的实证检验。这一问题关涉智媒时代新闻传播的公共性与公正性，亟须探索可行的可见性管理之策。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
    ],
    "interview_report": [
        '三大日系便利店巨头7-11、全家、罗森，在中国开出2000家店，分别用了15年、16年和23年，N企业只用了3年。有人提问："N企业和7－11有什么区别？"其答复："表面上看，我们是一家连锁便利店，其实我们是一家数据科技公司。"迥异于传统便利店，N企业依托人工贴拍信息采集员、监控摄像头与智能传感器大规模采集数据，训练算法模型，开展了一项让中央大脑全面接管人类决策的算法实验。（刘战伟，《"蜂王"统令"工蜂"》）',
        '一个店二三十个摄像头，监控时时刻刻在监视你，要是离开监控区域3分钟以上后台就会语音喊你，问你在干嘛！马上回到监控区域。晚上夜班即使没人也不能休息，每15分钟没有动静，员工就要面临罚款（N2，2022年3月26日）。你刚查完库存，明知道没货了，但没有找货的动作是需要扣钱的，还有咖啡机的问题，机器人喊三声没加奶或者清洗咖啡机就扣钱。N企业所有的钱都用来买监控了，他不仅是为了监督顾客，更是监督员工（N4，2022年3月30日）。（刘战伟，《"蜂王"统令"工蜂"》）',
    ],
    "theoretical": [
        '尽管"可见性"并未以高度理论化的形式密集出现于中国新闻传播学教材和专著中，但回顾其在传播学的建构与发展，不难发现其基础性作用。在人际传播情境下，早如齐美尔已探讨了凝视所产生的互视可见性；在大众传播情境下，约翰·汤普森转向关注印刷媒体、电视等媒介对社会行动者可见性的影响；在网络传播情境中，杰弗里·特里姆等人又提出了"传播可见性"的三重维度，强调用户管理可见性的可供性与可能性。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
        '二者共同的局限在于，无法解释可见性如何随着情境变化和时间推移而诞生、演变或消亡。也就是说，关于情境与过程的研究视角相对缺乏。作为可见性研究的代表性人物，布里根蒂在理论化"可见性"时，先以制度为其定位，将其界定为"或多或少固定的互动模式"，并强调其"高度依赖情境及社会、技术、政治的复杂安排"，突显其动态性和情境化特点。（黄阳坤，《平台算法如何形塑新闻机构的可见性？》）',
    ],
}

# v1.1 新增：节奏要求——基于真实论文实测值校准
RHYTHM_REQUIREMENTS: Dict[str, Any] = {
    "sentence_length_variance": {"min": 8.0, "max": 25.0, "ideal": 15.0},
    "paragraph_opening_diversity_min": 0.6,
    "max_consecutive_same_opening": 2,
    "short_sentence_ratio_min": 0.15,  # 短句（≤15字）占比≥15%
    "long_sentence_ratio_max": 0.40,   # 长句（>50字）占比≤40%
}

# v1.1 新增："人味"特征清单——修改Agent必须体现至少5项
HUMAN_VOICE_FEATURES: List[str] = [
    "戏剧性经验开篇——用具体数据/案例/引语开篇，不用'随着...的发展'",
    "格言式判断——用短句收束核心判断（如'数据是一种权力。'）",
    "悖论揭示——揭示'技术升级却带来劳动降级'式的反直觉发现",
    "反思追问——用'我们不禁要反思追问...'建立认知期待",
    "从个案到公共议题——'从个案上升至公共议题...'",
    "理论谦逊——'本研究从...出发'，而非'本研究创新性地...'",
    "自然缺口陈述——'然而，关于...我们知之甚少'",
    "批判性理论评估——'二者共同的局限在于...'",
    "高密度隐喻概念——如'蜂王/工蜂''幽灵劳动''电子圆形监狱'",
    "学者递进对话——'Dayan→Carlson→Thompson'式理论脉络",
    "历史演进判断——'在X时代，权力来源于Y'式排比",
    "俗语嵌入——'巧妇难为无米之炊'等中国俗语自然嵌入",
    "差异化定位——'迥异于X过往对Y的研究...'",
    "三重角色命名——'知识专家''知识领航人''知识修补师'",
    "中国语境强调——'在中国，随着X的深入推进...'",
]


# ============================================================================
# 约束注入器核心实现
# ============================================================================

class ConstraintInjector:
    """
    约束注入器：在每轮循环开始时为各 Agent 注入上下文。

    注入内容包括：
    1. 风格约束（从 config.py 的 STYLE_RULES 读取）
    2. ★用户初始指令快照（防止多轮后遗忘）
    3. 上一轮违规记录（style_violations）
    4. 上一轮评审反馈（review_feedback）
    5. 共享学习档案（user_style_profile）
    """

    def __init__(self, style_rules: Optional[Dict] = None):
        """
        初始化约束注入器。

        参数:
            style_rules: 风格规则字典。若为 None，则从 config.py 动态加载。
        """
        self.style_rules = style_rules or self._load_style_rules()
        self._snapshot_fixed: bool = False  # 标记初始指令快照是否已固化

    @staticmethod
    def _load_style_rules() -> Dict:
        """从 config.py 加载 STYLE_RULES（容错处理）"""
        try:
            # 尝试相对导入（作为包内模块运行时）
            try:
                from .config import STYLE_RULES
                return STYLE_RULES
            except ImportError:
                pass
            # 尝试绝对导入（作为独立模块运行时）
            try:
                from config import STYLE_RULES
                return STYLE_RULES
            except ImportError:
                pass
            # 兜底：使用内置默认规则
            return _DEFAULT_STYLE_RULES
        except Exception as e:
            # 严重错误：返回最小可用规则集
            return {
                "global": {
                    "total_words": 15000,
                    "tolerance": 0.10,
                    "max_dash_count": 15,
                    "max_semicolon_count": 10,
                    "max_colon_per_1000_words": 2,
                }
            }

    def _build_snapshot(self, state: PipelineState) -> str:
        """
        ★新增：构建用户初始指令快照。
        首轮调用时固化快照，后续轮次直接复用，防止多轮循环后指令漂移。

        参数:
            state: 当前 Pipeline 状态

        返回:
            固化后的初始指令快照文本
        """
        # 若已固化，直接返回 state 中的快照
        if self._snapshot_fixed and state.get("initial_instruction_snapshot"):
            return state["initial_instruction_snapshot"]

        initial_instruction = state.get("initial_instruction", "").strip()
        if not initial_instruction:
            # 没有初始指令时返回空快照
            return ""

        # 构建结构化快照（包含原始指令 + 提取的关键要素）
        snapshot_parts = [
            "【用户初始指令快照（请严格遵守，禁止偏离）】",
            f"快照固化时间：{datetime.now().isoformat()}",
            f"研究类型：{state.get('research_type', 'qualitative')}",
            f"目标期刊：{state.get('journal_style', 'xwycbyj')}",
            "",
            "=== 初始指令原文 ===",
            initial_instruction,
            "",
            "=== 关键要素提取 ===",
        ]

        # 简单的关键要素提取（关键词、主题）
        keywords = self._extract_keywords(initial_instruction)
        if keywords:
            snapshot_parts.append(f"核心关键词：{', '.join(keywords[:10])}")

        # 标记已固化
        self._snapshot_fixed = True
        return "\n".join(snapshot_parts)

    @staticmethod
    def _extract_keywords(text: str) -> List[str]:
        """
        从文本中提取关键词（简化版，基于停用词过滤）。

        参数:
            text: 输入文本

        返回:
            关键词列表
        """
        if not text:
            return []
        # 简化实现：按标点切分后过滤过短 token
        import re
        # 去除常见标点
        cleaned = re.sub(r'[，。、；：！？""''（）()\[\]【】《》\s]+', ' ', text)
        tokens = [t.strip() for t in cleaned.split() if len(t.strip()) >= 2]
        # 去重保序
        seen = set()
        keywords = []
        for t in tokens:
            if t not in seen:
                seen.add(t)
                keywords.append(t)
        return keywords

    def _build_style_context(self, agent_name: str) -> str:
        """
        为指定 Agent 生成风格约束上下文。

        参数:
            agent_name: Agent 名称（见 AGENT_NAMES）

        返回:
            风格约束文本
        """
        g = self.style_rules.get("global", {})
        parts = [f"【写作风格约束 - {AGENT_CN_NAMES.get(agent_name, agent_name)}】"]

        # 全局约束
        parts.append(
            f"全文字数上限 {g.get('total_words', 15000)} 字"
            f"（±{int(g.get('tolerance', 0.10) * 100)}% 容差）"
        )
        parts.append(
            f"破折号 ≤ {g.get('max_dash_count', 15)} 处，"
            f"分号 ≤ {g.get('max_semicolon_count', 10)} 处"
        )
        parts.append(
            f"冒号密度 ≤ {g.get('max_colon_per_1000_words', 2)} 处/千字"
        )
        parts.append("禁止断裂式表达，禁止空洞修饰语")

        # 章节级约束（按 Agent 职责匹配）
        section_map = {
            "abstract_reviser": "abstract",
            "introduction_reviser": "introduction",
            "literature_review_reviser": "literature_review",
            "findings_reviser": "findings",
        }
        section_key = section_map.get(agent_name)
        if section_key and section_key in self.style_rules:
            section_rules = self.style_rules[section_key]
            if isinstance(section_rules, dict):
                if "words" in section_rules:
                    parts.append(f"本章字数：{section_rules['words']} 字")
                if "forbidden" in section_rules:
                    parts.append(f"本章禁止：{', '.join(section_rules['forbidden'])}")

        # 全文润色者：注入所有章节约束
        if agent_name == "full_text_polisher":
            for section, rules in self.style_rules.items():
                if section in ("global", "title"):
                    continue
                if isinstance(rules, dict) and "words" in rules:
                    parts.append(f"  {section}: {rules['words']} 字")

        # 文献审计者：补充文献相关约束
        if agent_name == "literature_auditor":
            parts.append("中文 CSSCI 期刊文献 ≥ 8 条")
            parts.append("禁止装饰性引用、张冠李戴、DOI 不实")

        # 外审专家：注入评分维度提示
        if agent_name == "external_reviewer":
            parts.append("9 维度评分（阈值 95），每维度需 ≥2 个原文证据")
            parts.append("每条意见必须标注目标 Agent 与修改优先级")

        return "\n".join(parts)

    def _build_voice_context(self, research_type: str) -> str:
        """
        ★v1.1新增：构建声音范本上下文——必须模仿，而非参考。

        核心策略：声音优先、规则兜底。先内化目标文风，再遵守禁止规则。
        将 VOICE_SAMPLES、RHYTHM_REQUIREMENTS、HUMAN_VOICE_FEATURES 注入到
        Agent 指令中，使 Agent 在修改时始终以真实顶刊论文为目标文风。

        参数:
            research_type: 研究类型（computational/qualitative/digital_sociology/
                          quantitative/mixed/interview_report/theoretical）

        返回:
            声音范本上下文文本
        """
        samples = VOICE_SAMPLES.get(
            research_type, VOICE_SAMPLES.get("qualitative", [])
        )
        rhythm = RHYTHM_REQUIREMENTS

        parts = [
            "【目标文风——你必须模仿，而非参考】",
            "以下是你必须模仿的目标文风。你的输出应在句式结构、句长节奏",
            "（长句30-50字铺陈+短句10-20字收束）、概念密度、段落推进方式上",
            "与范本一致。这不是'参考'，而是'目标'——如果你的输出读起来不像",
            "范本那样'一个思维清晰的人在说话'，就是失败。",
            "",
            "=== 范本段落 ===",
        ]

        # 注入前3个范本（避免指令过长）
        for i, sample in enumerate(samples[:3], 1):
            parts.append(f"【范本{i}】\n{sample}\n")

        # 节奏要求
        parts.append("\n=== 节奏要求 ===")
        parts.append(
            f"- 句长方差: {rhythm['sentence_length_variance']['min']}-"
            f"{rhythm['sentence_length_variance']['max']}"
            f"（理想{rhythm['sentence_length_variance']['ideal']}）"
        )
        parts.append(
            f"- 段落开头多样性: ≥{rhythm['paragraph_opening_diversity_min']}"
        )
        parts.append(
            f"- 短句（≤15字）占比: ≥{rhythm['short_sentence_ratio_min']}"
        )
        parts.append(
            f"- 长句（>50字）占比: ≤{rhythm['long_sentence_ratio_max']}"
        )

        # 人味特征清单
        parts.append("\n=== 人味特征清单（修改后至少体现5项）===")
        for i, feat in enumerate(HUMAN_VOICE_FEATURES, 1):
            parts.append(f"{i}. {feat}")

        return "\n".join(parts)

    def _build_violation_context(self, state: PipelineState) -> str:
        """
        构建上一轮违规记录上下文。

        参数:
            state: 当前 Pipeline 状态

        返回:
            违规记录文本（无违规时返回空字符串）
        """
        violations = state.get("style_violations", [])
        if not violations:
            return ""

        parts = ["【上一轮风格违规记录（本轮必须修复）】"]
        for i, v in enumerate(violations, 1):
            parts.append(f"{i}. {v}")
        return "\n".join(parts)

    def _build_review_feedback_context(self, state: PipelineState) -> str:
        """
        构建上一轮评审反馈上下文。

        参数:
            state: 当前 Pipeline 状态

        返回:
            评审反馈文本（无反馈时返回空字符串）
        """
        feedback = state.get("review_feedback")
        if not feedback:
            return ""

        parts = ["【上一轮评审反馈】"]
        if isinstance(feedback, dict):
            score = feedback.get("review_score")
            if score is not None:
                parts.append(f"上一轮总分：{score}")
            dim_scores = feedback.get("dimension_scores", {})
            if dim_scores:
                parts.append("各维度得分：")
                for dim, s in dim_scores.items():
                    parts.append(f"  - {dim}: {s}")
            suggestions = feedback.get("suggestions", [])
            for i, s in enumerate(suggestions, 1):
                parts.append(f"{i}. {s}")
        else:
            parts.append(str(feedback))

        return "\n".join(parts)

    def _build_learning_context(self, state: PipelineState, agent_name: str) -> str:
        """
        构建共享学习档案上下文（用户风格偏好）。

        参数:
            state: 当前 Pipeline 状态
            agent_name: Agent 名称

        返回:
            学习档案文本（无档案时返回空字符串）
        """
        profile = state.get("user_style_profile")
        if not profile or not isinstance(profile, dict):
            return ""

        parts = [f"【共享学习档案 - {AGENT_CN_NAMES.get(agent_name, agent_name)}】"]
        pref = profile.get("user_style_preferences", {})

        if pref.get("hates_colon_in_body"):
            parts.append("⚠ 用户厌恶正文句中冒号，请严格避免")
        if pref.get("prefers_short_paragraphs") is True:
            parts.append("⚠ 用户偏好短段落（150-250 字）")
        forbidden = pref.get("forbidden_phrases", [])
        if forbidden:
            parts.append(f"⚠ 用户反感用语：{', '.join(forbidden)}")
        max_dash = pref.get("max_dash_tolerance", 15)
        if max_dash < 15:
            parts.append(f"⚠ 用户破折号容忍度低：≤ {max_dash} 处")

        theories = profile.get("theoretical_preferences", {}).get("preferred_theories", [])
        if theories:
            parts.append(f"💡 用户偏好理论：{', '.join(theories[-3:])}")

        # 仅当有内容时返回
        if len(parts) > 1:
            return "\n".join(parts)
        return ""

    def inject(self, state: PipelineState) -> PipelineState:
        """
        执行约束注入主流程。

        参数:
            state: 当前 Pipeline 状态

        返回:
            更新后的 Pipeline 状态
        """
        round_num = state.get("round_number", 1)
        error_log = state.get("error_log", [])

        try:
            # ===== Step 1: 固化初始指令快照（★v1.0新增） =====
            snapshot = self._build_snapshot(state)
            if snapshot:
                state["initial_instruction_snapshot"] = snapshot
                error_log.append(
                    f"[第{round_num}轮] ConstraintInjector: 已注入初始指令快照"
                )

            # ★v1.1新增：构建声音范本上下文（声音优先、规则兜底）
            research_type = state.get("research_type", "qualitative")
            voice_context = self._build_voice_context(research_type)

            # ★v1.2新增：构建字数预算硬约束（事前约束，防止字数膨胀）
            paper = self._get_current_paper(state)
            current_words = self._count_chinese_words(paper)
            target_words = state.get("user_target_words", 15000)
            tolerance = state.get("word_count_tolerance", 0.1)
            section_words = self._count_section_words(paper)

            # 动态导入 build_word_budget_constraint（避免循环导入）
            try:
                from .config import build_word_budget_constraint as _build_constraint
            except ImportError:
                from config import build_word_budget_constraint as _build_constraint

            word_budget_constraint = _build_constraint(
                target_words=target_words,
                current_words=current_words,
                section_words=section_words,
                tolerance=tolerance,
            )

            # ===== Step 2: 为每个 Agent 生成并注入约束上下文 =====
            for agent_name in AGENT_NAMES:
                instruction_key = f"{agent_name}_instruction"
                # 基础风格约束
                context_parts = [self._build_style_context(agent_name)]

                # ★v1.1新增：注入声音范本（声音优先、规则兜底）
                # 文献审计者不涉及文风修改，跳过声音注入
                if agent_name != "literature_auditor" and voice_context:
                    context_parts.append("")
                    context_parts.append(voice_context)

                # ★v1.2新增：注入字数预算硬约束（每个修改型Agent都需要）
                if agent_name != "literature_auditor" and word_budget_constraint:
                    context_parts.append("")
                    context_parts.append(word_budget_constraint)

                # 注入初始指令快照（每个 Agent 都需要看到，防止遗忘）
                if snapshot:
                    context_parts.append("")
                    context_parts.append(snapshot)

                # 注入上一轮违规记录
                violation_ctx = self._build_violation_context(state)
                if violation_ctx:
                    context_parts.append("")
                    context_parts.append(violation_ctx)

                # 注入上一轮评审反馈
                feedback_ctx = self._build_review_feedback_context(state)
                if feedback_ctx:
                    context_parts.append("")
                    context_parts.append(feedback_ctx)

                # 注入共享学习档案
                learning_ctx = self._build_learning_context(state, agent_name)
                if learning_ctx:
                    context_parts.append("")
                    context_parts.append(learning_ctx)

                # 写入 instruction 字段
                state[instruction_key] = "\n".join(context_parts)

            # ===== Step 3: 记录活跃约束（供 StyleGuard 引用） =====
            state["active_constraints"] = {
                "style_rules": self.style_rules,
                "injected_at_round": round_num,
                "injected_at": datetime.now().isoformat(),
                "agents_injected": list(AGENT_NAMES),
                "voice_samples_injected": research_type,  # ★v1.1新增
                "word_budget_injected": True,  # ★v1.2新增
                "target_words": target_words,
                "current_words": current_words,
            }

            error_log.append(
                f"[第{round_num}轮] ConstraintInjector: 已为 {len(AGENT_NAMES)} 个 Agent 注入约束"
                f"（含声音范本: {research_type}, 字数预算: {target_words}字）"
            )
            state["error_log"] = error_log

        except Exception as e:
            error_log.append(
                f"[第{round_num}轮] ConstraintInjector 异常: {type(e).__name__}: {e}"
            )
            state["error_log"] = error_log

        return state

    @staticmethod
    def _get_current_paper(state: PipelineState) -> str:
        """获取当前论文内容（v1.2新增：辅助字数预算注入）"""
        for key in [
            "full_text_polisher_output",
            "findings_reviser_output",
            "literature_review_reviser_output",
            "introduction_reviser_output",
            "abstract_reviser_output",
            "paper_content",
        ]:
            val = state.get(key)
            if val:
                return val
        return state.get("paper_content", "")

    @staticmethod
    def _count_chinese_words(text: str) -> int:
        """计算中文字数（v1.2新增）"""
        if not text:
            return 0
        import re
        chinese_chars = re.findall(r'[一-鿿]', text)
        return len(chinese_chars)

    @staticmethod
    def _count_section_words(paper: str) -> Dict[str, int]:
        """计算论文各章节的当前字数（v1.2新增）"""
        import re
        section_words = {}

        section_patterns = [
            ("abstract", r"(?:摘\s*要|Abstract)[：:\n]"),
            ("introduction", r"(?:一\s*[、.．]|引\s*言|绪\s*论)[：:\n]"),
            ("literature_review", r"(?:二\s*[、.．]|文献回顾|文献综述|研究综述)[：:\n]"),
            ("method", r"(?:三\s*[、.．]|研究方法|研究设计)[：:\n]"),
            ("findings", r"(?:四\s*[、.．]|研究发现|研究结果|分析与发现)[：:\n]"),
            ("conclusion", r"(?:五\s*[、.．]|结语|结论|讨论与结论)[：:\n]"),
        ]

        positions = []
        for section_name, pattern in section_patterns:
            match = re.search(pattern, paper, re.IGNORECASE)
            if match:
                positions.append((match.start(), section_name))

        positions.sort(key=lambda x: x[0])

        for i, (start, section_name) in enumerate(positions):
            if i + 1 < len(positions):
                end = positions[i + 1][0]
            else:
                end = len(paper)
            section_text = paper[start:end]
            chinese_chars = re.findall(r'[一-鿿]', section_text)
            section_words[section_name] = len(chinese_chars)

        return section_words


# ============================================================================
# 默认风格规则（兜底，当 config.py 不可用时使用）
# ============================================================================

_DEFAULT_STYLE_RULES: Dict[str, Any] = {
    "global": {
        "total_words": 15000,
        "tolerance": 0.10,
        "max_dash_count": 15,
        "max_colon_per_1000_words": 2,
        "max_semicolon_count": 10,
        "max_ellipsis_in_body": 0,
        "forbidden_patterns": [
            "第一，.*第二，.*第三",
            "首先，.*其次，.*再次",
            "一方面，.*另一方面",
        ],
        "forbidden_phrases": [
            "深刻", "极具", "丰富而多元", "复杂而深刻",
            "不可或缺", "至关重要", "众所周知", "不言而喻", "毋庸置疑",
        ],
        "max_words_per_sentence": 60,
        "max_words_per_paragraph": 400,
        "min_words_per_paragraph": 100,
    },
    "abstract": {"words": 350, "forbidden": ["分号", "引号", "破折号", "第一", "第二", "第三"]},
    "introduction": {"words": 600},
    "literature_review": {"words": 2000},
    "method": {"words": 800},
    "findings": {"words": 3750, "min_words": 3500, "max_words": 4000},
    "conclusion": {"words": 1750, "min_words": 1500, "max_words": 2000},
}


# ============================================================================
# Pipeline 节点入口函数
# ============================================================================

def constraint_injector_node(state: PipelineState) -> PipelineState:
    """
    在核心 agent 执行前注入风格约束和初始指令快照。

    作为 LangGraph 节点入口函数，与 Pipeline 主流程兼容。
    每轮循环开始时调用，确保各 Agent 始终在最新约束下工作，
    且不会因多轮迭代而遗忘用户初始指令。

    参数:
        state: 当前 Pipeline 状态

    返回:
        注入约束后的 Pipeline 状态
    """
    injector = ConstraintInjector()
    return injector.inject(state)


# ============================================================================
# 使用示例
# ============================================================================

if __name__ == "__main__":
    # 模拟一个初始状态
    demo_state: PipelineState = {
        "paper_content": "（论文初稿内容）",
        "paper_version": 1,
        "round_number": 2,
        "initial_instruction": "请围绕'短视频算法推荐对青少年价值观塑造的影响'展开，"
                               "采用定性研究方法，目标期刊为《新闻与传播研究》。",
        "research_type": "qualitative",
        "journal_style": "xwycbyj",
        "style_violations": ["破折号超限: 18/15", "禁止用语 '至关重要': 2 处"],
        "review_feedback": {
            "review_score": 88,
            "dimension_scores": {"writing_style": 10, "academic_depth": 13},
            "suggestions": ["摘要需删除所有分号", "引言需补充数据锚点"],
        },
        "user_style_profile": {
            "user_style_preferences": {
                "hates_colon_in_body": True,
                "forbidden_phrases": ["在新时代背景下"],
                "max_dash_tolerance": 10,
            },
            "theoretical_preferences": {"preferred_theories": ["议程设置", "框架理论"]},
        },
        "error_log": [],
    }

    result = constraint_injector_node(demo_state)
    print("=== 注入完成 ===")
    print(f"已注入 Agent 数：{len(AGENT_NAMES)}")
    print(f"错误日志条数：{len(result.get('error_log', []))}")
    print("\n=== external_reviewer_instruction 预览 ===")
    print(result.get("external_reviewer_instruction", "")[:500])
