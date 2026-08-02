"""
============================================================================
幻觉抑制模块：Faithfulness 校验 + 自动重检索
============================================================================

RAG 最大的产品风险是什么？不是检索不准，而是"编造原文没有的内容"。
用户问 "公司去年营收多少"，模型可能把"净利润"当"营收"说，或者自己编数字。

这个模块做的事：
  1. 答案生成后，把"答案里的每个事实"和"召回的原文片段"做比对
  2. 如果某个事实在原文里找不到依据 → 标记为 hallucination
  3. 幻觉超过阈值 → 自动重新检索 + 重新生成

核心指标 Faithfulness：
  faithfulness = (原文能支撑的事实数) / (答案里总事实数)

目标：faithfulness ≥ 0.6（v1 用数字锚点策略，阈值设 0.6 比较合理）
============================================================================
"""

from typing import List, Dict, Any
import re


# ============================================================================
# 幻觉检测器
# ============================================================================

class FaithfulnessChecker:
    """
    幻觉检测器

    v1 策略：数字锚点 + 关键词重合
      - 提取答案中的数字（"3项"、"240万元"）
      - 检查这些数字在原文中是否出现
      - 出现 → 有依据；不出现 → 可疑

    为什么用数字锚点：
      RAG 答错最多的情况是数字不对——把净利润当营收、把人数记错。
      数字是事实的"骨架"，数字对了，其他描述大概率也对。

    使用方式：
        checker = FaithfulnessChecker(threshold=0.6)
        result = checker.check(
            answer="学院新增3项基金，总经费240万元",
            chunks=[{"text": "新增国家自然科学基金项目3项，总经费240万元", "source": "报告.txt"}]
        )
    """

    def __init__(self, threshold: float = 0.6):
        self.threshold = threshold

    # ---------- 主要接口 ----------

    def check(
        self,
        answer: str,
        chunks: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        检测答案对原文的忠实度

        返回:
            {
                "faithfulness": 0.85,         # 忠实度
                "hallucinations": [...],      # 可疑陈述
                "passed": True,               # 是否过阈值
                "need_re_retrieve": False,    # 是否需要重检索
                "details": {...}              # 明细
            }
        """

        # 1. 把答案拆成"原子事实"
        claims = self._extract_claims(answer)

        if not claims:
            return {
                "faithfulness": 1.0,
                "hallucinations": [],
                "passed": True,
                "need_re_retrieve": False,
                "details": {"total_claims": 0, "supported_claims": 0, "unsupported_claims": 0},
            }

        # 2. 拼接参考文本
        reference_text = "\n".join([
            c.get("text", "") for c in chunks
        ])

        # 3. 逐条事实验证
        supported = 0
        hallucinations = []

        for claim in claims:
            is_supported, reason = self._verify_claim(claim, reference_text)
            if is_supported:
                supported += 1
            else:
                hallucinations.append({
                    "claim": claim,
                    "reason": reason,
                })

        # 4. 计算指标
        faithfulness = round(supported / len(claims), 3) if claims else 1.0

        return {
            "faithfulness": faithfulness,
            "hallucinations": hallucinations,
            "passed": faithfulness >= self.threshold,
            "need_re_retrieve": faithfulness < self.threshold,
            "details": {
                "total_claims": len(claims),
                "supported_claims": supported,
                "unsupported_claims": len(hallucinations),
            },
        }

    # ---------- 事实提取 ----------

    def _extract_claims(self, text: str) -> List[str]:
        """从答案文本中拆分原子事实"""

        # 清理 markdown 格式
        text = re.sub(r'\*\*|#|>|-', '', text)
        text = re.sub(r'\n{2,}', '\n', text)

        # 按句号、分号、换行拆分
        sentences = re.split(r'[。；;.\n]', text)
        sentences = [s.strip() for s in sentences if len(s.strip()) > 8]

        # 过滤非事实性语句
        non_fact_patterns = [
            r'^如果.*需要',
            r'^建议.*',
            r'^请注意',
            r'^以上.*',
            r'^供您.*',
            r'^如有.*',
            r'^#+',           # markdown 标题
            r'^根据.*报告',    # 引导句
            r'^数据来源',      # 数据来源标注
            r'^这些数据',      # 总结句
            r'^作为对比',      # 对比过渡
            r'^这一',          # 评价句
            r'^此外',          # 补充过渡
            r'^同时',          # 并列过渡
            # 过滤 LLM 推导/计算句：这些是合理推理，原文没有原句，不应扣分
            r'.*[约为计达].*\d.*[乘除加减].*',   # 如"约为140人（350 × 40%）"
            r'.*意味着.*\d',                      # 如"这意味着技术岗位约140人"
            r'.*即\s*\d',                         # 如"即约140人"
            r'.*折合.*\d',                        # 如"折合约140人"
            r'.*换[算成]为.*\d',                  # 如"换算为..."
        ]

        claims = []
        for s in sentences:
            should_keep = True
            for pattern in non_fact_patterns:
                if re.match(pattern, s):
                    should_keep = False
                    break
            if should_keep:
                claims.append(s)

        return claims

    # ---------- 事实验证 ----------

    def _verify_claim(self, claim: str, reference_text: str) -> tuple:
        """
        验证单条事实是否被原文支撑

        返回:
            (True, "")  → 有支撑
            (False, "原因") → 可疑
        """

        # 提取数字（"事实锚点"）—— "3项", "240 万元", "92.5%" 都会抓到
        numbers_in_claim = re.findall(
            r'\d+(?:\.\d+)?\s*(?:亿|万|千|百|%|倍|个|项|篇|人|元|美元)?',
            claim
        )
        # 去掉数字和单位之间的空格（"240 万" → "240万"）
        numbers_in_claim = [re.sub(r'\s+', '', n) for n in numbers_in_claim]

        # 参考文本同样做去空格归一化（"3 项" → "3项"）
        ref_normalized = re.sub(r'(\d)\s+(\.?\d*\s*(?:亿|万|千|百|%|倍|个|项|篇|人|元|美元)?)', r'\1\2', reference_text)
        ref_normalized = re.sub(r'\s+', '', ref_normalized)

        if not numbers_in_claim:
            # 无数字 → 用关键词重合度
            claim_words = set(_tokenize(claim))
            ref_words = set(_tokenize(ref_normalized))
            if len(claim_words) == 0:
                return True, ""
            overlap = len(claim_words & ref_words) / len(claim_words)
            if overlap > 0.4:
                return True, ""
            return False, f"关键词重合度仅 {overlap:.0%}"

        # 有数字：数字必须在原文出现（用归一化后的文本比对）
        matched = 0
        missing = []
        for num in numbers_in_claim:
            if num in ref_normalized:
                matched += 1
            else:
                missing.append(num)

        ratio = matched / len(numbers_in_claim)

        if ratio >= 0.5:
            return True, ""
        else:
            return False, f"数字 {missing} 在原文中未找到"


# ============================================================================
# 中文分词
# ============================================================================

def _tokenize(text: str) -> List[str]:
    try:
        import jieba
        return list(jieba.cut(text))
    except ImportError:
        return list(text)


# ============================================================================
# 带幻觉校验的查询管道
# ============================================================================

class VerifiedQueryPipeline:
    """
    查询 + 校验 + 必要时重试

    流程：
      用户问题
        → hybrid_search.search()  → 取 chunks
        → engine.query()          → 拿 answer
        → checker.check()         → faithfulness
          ↓                       ↓
        通过                     不通过（扩大检索重试，最多 2 次）
    """

    def __init__(
        self,
        engine,           # RAGEngine
        hybrid_search,    # HybridSearch
        checker: FaithfulnessChecker = None,
        max_retries: int = 2,
    ):
        self.engine = engine
        self.hybrid_search = hybrid_search
        self.checker = checker or FaithfulnessChecker()
        self.max_retries = max_retries

    def query(self, question: str, top_k: int = 5) -> Dict[str, Any]:
        """
        带幻觉校验的查询
        """

        # Step 1: 混合检索取上下文
        chunks = self.hybrid_search.search(self.engine, question, top_k=top_k)

        for attempt in range(self.max_retries + 1):
            # Step 2: 调 engine 生成答案
            engine_result = self.engine.query(question, mode="mini")
            answer = engine_result.get("answer", "")

            # Step 3: 校验
            check_result = self.checker.check(answer, chunks)

            if check_result["passed"]:
                return {
                    "answer": answer,
                    "chunks": chunks,
                    "faithfulness": check_result["faithfulness"],
                    "hallucinations": check_result.get("hallucinations", []),
                    "retries": attempt,
                    "query_time_ms": engine_result.get("query_time_ms", 0),
                    "status": "ok",
                }

            # 不通过 → 扩大检索
            if attempt < self.max_retries:
                chunks = self.hybrid_search.search(
                    self.engine, question, top_k=top_k * (attempt + 2)
                )

        # 重试耗尽，返回最后一次结果 + 警告
        return {
            "answer": answer,
            "chunks": chunks,
            "faithfulness": check_result["faithfulness"],
            "hallucinations": check_result.get("hallucinations", []),
            "retries": self.max_retries,
            "query_time_ms": engine_result.get("query_time_ms", 0),
            "status": "max_retries_exceeded",
            "warning": f"经 {self.max_retries} 次重检索，faithfulness 仍低于阈值",
        }
