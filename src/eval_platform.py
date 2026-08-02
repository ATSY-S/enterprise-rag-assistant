"""
============================================================================
A/B 对比评测平台：可配置的 RAG 质量评测实验平台
============================================================================

不是跑一个 eval 脚本，而是搭一个"评测实验平台"：

功能：
  1. 评测集管理 —— 新增/编辑/删除评测题目、分类标签、难度标注
  2. 对比实验 —— 改切片策略前后、换 embedding 前后、加不加重排序
  3. 多指标输出 —— Faithfulness, Answer Relevancy, Context Precision, Context Recall
  4. 历史结果对比 —— 每次实验生成报告，可对比查看

指标说明：
  - Faithfulness:       答案中的事实有多少被原文支撑（v1 用数字锚点）
  - Answer Relevancy:   答案和问题的相关度（关键词重合）
  - Context Precision:  召回的 chunk 平均分（去重率）
  - Context Recall:     召回的文本覆盖了参考答案多少关键词

使用方式：
    platform = EvalPlatform(kb_manager=kb_mgr, eval_dir="./eval_data")
    platform.add_question("公司2024年的营收是多少？", expected_answer="500亿", difficulty="easy")
    report = platform.run_eval(experiment_name="baseline_v1", kb_id="kb_xxx")
============================================================================
"""

import json
import os
import uuid
from typing import List, Dict, Any, Optional
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, asdict


# ============================================================================
# 数据模型
# ============================================================================

@dataclass
class EvalQuestion:
    """评测题目"""
    id: str
    question: str
    expected_answer: str          # 参考答案
    category: str = "general"     # 分类：factual / comparison / reasoning / aggregation
    difficulty: str = "easy"      # easy / medium / hard
    tags: List[str] = None

    def __post_init__(self):
        if self.tags is None:
            self.tags = []


@dataclass
class EvalResult:
    """单题评测结果"""
    question_id: str
    question: str
    answer: str
    expected_answer: str
    metrics: Dict[str, float]     # faithfulness, relevancy, precision, recall
    passed: bool
    query_time_ms: int


@dataclass
class ExperimentReport:
    """一次实验的完整报告"""
    experiment_name: str
    created_at: str
    config: Dict[str, Any]
    results: List[Dict]
    summary: Dict[str, Any]
    by_difficulty: Dict[str, Any] = None
    by_category: Dict[str, Any] = None
    comparison: Optional[Dict[str, Any]] = None


# ============================================================================
# 评测平台
# ============================================================================

class EvalPlatform:
    """
    评测平台

    使用方式：
        platform = EvalPlatform(kb_manager=kb_mgr, eval_dir="./eval_data")
        platform.add_question("公司去年营收多少？", expected_answer="500亿")
        report = platform.run_eval(experiment_name="baseline_v1", kb_id="kb_xxx")
    """

    def __init__(
        self,
        kb_manager,           # KnowledgeBaseManager
        eval_dir: str = "./eval_data",
    ):
        self.kb_manager = kb_manager
        self.eval_dir = Path(eval_dir)
        self.eval_dir.mkdir(parents=True, exist_ok=True)

        # 评测集文件
        self._questions_file = self.eval_dir / "questions.json"
        self._reports_dir = self.eval_dir / "reports"
        self._reports_dir.mkdir(exist_ok=True)

        # 加载
        self._questions: Dict[str, EvalQuestion] = self._load_questions()

    # ==================== 评测集管理 ====================

    def add_question(
        self,
        question: str,
        expected_answer: str,
        category: str = "general",
        difficulty: str = "easy",
        tags: List[str] = None,
    ) -> str:
        """新增评测题，返回题目 ID"""
        qid = f"eq_{uuid.uuid4().hex[:6]}"

        q = EvalQuestion(
            id=qid,
            question=question,
            expected_answer=expected_answer,
            category=category,
            difficulty=difficulty,
            tags=tags or [],
        )
        self._questions[qid] = q
        self._save_questions()
        return qid

    def remove_question(self, qid: str) -> bool:
        """删除评测题"""
        if qid not in self._questions:
            return False
        del self._questions[qid]
        self._save_questions()
        return True

    def list_questions(
        self,
        category: str = None,
        difficulty: str = None,
    ) -> List[Dict[str, Any]]:
        """列出评测题（支持筛选）"""
        result = []
        for q in self._questions.values():
            if category and q.category != category:
                continue
            if difficulty and q.difficulty != difficulty:
                continue
            result.append({
                "id": q.id,
                "question": q.question,
                "expected_answer": q.expected_answer,
                "category": q.category,
                "difficulty": q.difficulty,
                "tags": q.tags,
            })
        return result

    def get_question_count(self) -> Dict[str, Any]:
        """按维度的题目数量统计"""
        by_category: Dict[str, int] = {}
        by_difficulty: Dict[str, int] = {}
        for q in self._questions.values():
            by_category[q.category] = by_category.get(q.category, 0) + 1
            by_difficulty[q.difficulty] = by_difficulty.get(q.difficulty, 0) + 1

        return {
            "total": len(self._questions),
            "by_category": by_category,
            "by_difficulty": by_difficulty,
        }

    def seed_demo_questions(self) -> List[str]:
        """初始化演示评测题（v1 开发阶段用）"""
        demo_qs = [
            {
                "question": "公司2024年度营收是多少？同比增长多少？",
                "expected_answer": "公司营收1.2亿元，同比增长15%",
                "category": "factual",
                "difficulty": "easy",
                "tags": ["营收", "数字"],
            },
            {
                "question": "公司软件服务收入占比多少？",
                "expected_answer": "软件服务收入占比65%",
                "category": "factual",
                "difficulty": "easy",
                "tags": ["营收", "数字"],
            },
            {
                "question": "公司目前有多少员工？技术人员占比多少？",
                "expected_answer": "员工总数350人，技术人员占比40%",
                "category": "factual",
                "difficulty": "easy",
                "tags": ["人员", "数字"],
            },
            {
                "question": "公司实验室面积和设备数量分别是多少？",
                "expected_answer": "实验室总面积3200平方米，拥有120台高性能计算节点",
                "category": "factual",
                "difficulty": "medium",
                "tags": ["设施", "数字"],
            },
            {
                "question": "公司在哪些城市设有分支机构？研发部团队规模和负责人是谁？",
                "expected_answer": "北京、上海、深圳、成都、武汉；研发部负责人李四，团队规模25人",
                "category": "comparison",
                "difficulty": "hard",
                "tags": ["对比", "综合分析"],
            },
        ]
        ids = []
        for q in demo_qs:
            qid = self.add_question(**q)
            ids.append(qid)
        return ids

    # ==================== 评测执行 ====================

    def run_eval(
        self,
        experiment_name: str,
        kb_id: str = None,
        question_ids: List[str] = None,
    ) -> Dict[str, Any]:
        """
        执行一次评测实验

        参数:
            experiment_name: 实验名称（如 "baseline_v1"）
            kb_id: 知识库 ID（None 表示使用第一个可用的）
            question_ids: 指定题目 ID 列表（None 表示全量）
        """
        # 获取查询管道
        if kb_id is None:
            # 取第一个可用的知识库
            kbs = self.kb_manager.list_kbs()
            if not kbs:
                return {"error": "没有可用的知识库，请先创建并上传文档"}
            kb_id = kbs[0]["id"]

        pipeline = self.kb_manager.get_query_pipeline(kb_id)
        if pipeline is None:
            return {"error": f"知识库 {kb_id} 引擎未初始化，请先上传文档"}

        # 确定要跑的题目
        if question_ids:
            target_qs = [q for qid, q in self._questions.items() if qid in question_ids]
        else:
            target_qs = list(self._questions.values())

        if not target_qs:
            return {"error": "没有可执行的评测题目"}

        # 逐题评测
        results: List[EvalResult] = []
        for q in target_qs:
            try:
                pipe_result = pipeline.query(q.question)
                answer = pipe_result.get("answer", "")
                faithfulness = pipe_result.get("faithfulness", 0.0)
                chunks = pipe_result.get("chunks", [])
                query_time = pipe_result.get("query_time_ms", 0)

                # 计算各项指标
                metrics = self._compute_metrics(
                    question=q,
                    answer=answer,
                    faithfulness=faithfulness,
                    chunks=chunks,
                )

                result = EvalResult(
                    question_id=q.id,
                    question=q.question,
                    answer=answer,
                    expected_answer=q.expected_answer,
                    metrics=metrics,
                    passed=faithfulness >= 0.6,
                    query_time_ms=query_time,
                )
                results.append(result)

            except Exception as e:
                results.append(EvalResult(
                    question_id=q.id,
                    question=q.question,
                    answer=f"[ERROR] {str(e)}",
                    expected_answer=q.expected_answer,
                    metrics={"faithfulness": 0.0, "relevancy": 0.0,
                             "precision": 0.0, "recall": 0.0},
                    passed=False,
                    query_time_ms=0,
                ))

        # 汇总
        summary = self._compute_summary(results)
        by_difficulty = self._group_by_dimension(results, target_qs, "difficulty")
        by_category = self._group_by_dimension(results, target_qs, "category")

        # 与上次实验对比
        comparison = self._compare_with_previous(experiment_name, summary)

        # 构建报告
        report = {
            "experiment_name": experiment_name,
            "created_at": datetime.now().isoformat(),
            "config": {
                "total_questions": len(target_qs),
                "kb_id": kb_id,
                "threshold_faithfulness": 0.6,
            },
            "summary": summary,
            "by_difficulty": by_difficulty,
            "by_category": by_category,
            "comparison": comparison,
            "results": [
                {
                    "question_id": r.question_id,
                    "question": r.question[:120],
                    "answer": r.answer[:200],
                    "expected_answer": r.expected_answer[:200],
                    "metrics": r.metrics,
                    "passed": r.passed,
                    "query_time_ms": r.query_time_ms,
                }
                for r in results
            ],
        }

        # 保存报告
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = self._reports_dir / f"{experiment_name}_{timestamp}.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

        return report

    def list_reports(self) -> List[Dict[str, Any]]:
        """列出历史实验报告"""
        reports = []
        for f in sorted(self._reports_dir.glob("*.json"), reverse=True):
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                reports.append({
                    "name": data.get("experiment_name", f.stem),
                    "created_at": data.get("created_at", ""),
                    "summary": data.get("summary", {}),
                    "kb_id": data.get("config", {}).get("kb_id", ""),
                })
            except Exception:
                pass
        return reports

    def get_report(self, report_name: str) -> Optional[Dict]:
        """获取指定报告详情"""
        for f in self._reports_dir.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if data.get("experiment_name") == report_name:
                    return data
            except Exception:
                pass
        return None

    # ==================== 指标计算 ====================

    def _compute_metrics(
        self,
        question: EvalQuestion,
        answer: str,
        faithfulness: float,
        chunks: List[Dict],
    ) -> Dict[str, float]:
        """
        计算 RAG 四项核心指标

        Faithfulness:      来自 VerifiedQueryPipeline（数字锚点）
        Answer Relevancy:  答案和期望答案的关键词重合度
        Context Precision: 召回的 chunk 平均分数
        Context Recall:    召回的文本覆盖了参考答案多少关键词
        """
        metrics = {
            "faithfulness": round(faithfulness, 3),
            "relevancy": 0.0,
            "precision": 0.0,
            "recall": 0.0,
        }

        # Answer Relevancy: 答案 vs 期望答案的关键词重合度
        metrics["relevancy"] = self._word_overlap(answer, question.expected_answer)

        # Context Precision: 召回的 chunk 平均分数
        if chunks:
            scores = [c.get("score", 0) for c in chunks if c.get("score")]
            if scores:
                metrics["precision"] = round(sum(scores) / len(scores), 3)

        # Context Recall: 召回的文本覆盖了参考答案多少关键词
        context_text = " ".join([c.get("text", "") for c in chunks])
        metrics["recall"] = self._word_overlap(context_text, question.expected_answer)

        return metrics

    def _word_overlap(self, text_a: str, text_b: str) -> float:
        """计算两个文本的关键词重合度"""
        try:
            from .faithfulness import _tokenize
        except ImportError:
            _tokenize = lambda x: list(x)

        words_a = set(_tokenize(text_a))
        words_b = set(_tokenize(text_b))

        if not words_a or not words_b:
            return 0.0

        intersection = words_a & words_b
        return round(len(intersection) / max(len(words_a), len(words_b)), 3)

    # ==================== 汇总统计 ====================

    def _compute_summary(self, results: List[EvalResult]) -> Dict[str, Any]:
        """计算汇总指标"""
        if not results:
            return {}

        n = len(results)
        avg = lambda key: round(
            sum(r.metrics.get(key, 0) for r in results) / n, 3
        )

        return {
            "total_questions": n,
            "passed": sum(1 for r in results if r.passed),
            "pass_rate": round(sum(1 for r in results if r.passed) / n, 3),
            "avg_faithfulness": avg("faithfulness"),
            "avg_relevancy": avg("relevancy"),
            "avg_precision": avg("precision"),
            "avg_recall": avg("recall"),
            "avg_query_time_ms": int(sum(r.query_time_ms for r in results) / n),
            "total_time_ms": int(sum(r.query_time_ms for r in results)),
        }

    def _group_by_dimension(
        self,
        results: List[EvalResult],
        questions: List[EvalQuestion],
        dimension: str,
    ) -> Dict[str, Any]:
        """按维度（难度/类别）分组统计"""
        q_map = {q.id: q for q in questions}
        groups: Dict[str, List] = {}

        for r in results:
            q = q_map.get(r.question_id)
            key = getattr(q, dimension, "unknown") if q else "unknown"
            if key not in groups:
                groups[key] = []
            groups[key].append(r)

        return {key: self._compute_summary(rs) for key, rs in groups.items()}

    def _compare_with_previous(
        self,
        current_name: str,
        current_summary: Dict,
    ) -> Optional[Dict[str, Any]]:
        """与上一次实验报告对比"""
        reports = sorted(self._reports_dir.glob("*.json"))
        if len(reports) < 1:
            return None

        # 找最近一次非当前实验的报告
        prev = None
        for rp in reversed(reports):
            try:
                with open(rp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("experiment_name") != current_name:
                    prev = data
                    break
            except Exception:
                pass

        if not prev:
            return None

        prev_summary = prev.get("summary", {})
        changes = {}
        for metric in ["avg_faithfulness", "avg_relevancy", "avg_precision", "avg_recall"]:
            prev_val = prev_summary.get(metric, 0)
            curr_val = current_summary.get(metric, 0)
            changes[metric] = {
                "previous": prev_val,
                "current": curr_val,
                "delta": round(curr_val - prev_val, 3),
            }

        return {
            "compared_with": prev.get("experiment_name", "unknown"),
            "compared_with_date": prev.get("created_at", ""),
            "changes": changes,
        }

    # ==================== 持久化 ====================

    def _load_questions(self) -> Dict[str, EvalQuestion]:
        """从 JSON 文件加载评测集"""
        if self._questions_file.exists():
            try:
                with open(self._questions_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                result = {}
                for item in data:
                    q = EvalQuestion(**item)
                    result[q.id] = q
                return result
            except Exception:
                return {}
        return {}

    def _save_questions(self) -> None:
        """保存评测集到 JSON 文件"""
        data = []
        for q in self._questions.values():
            data.append({
                "id": q.id,
                "question": q.question,
                "expected_answer": q.expected_answer,
                "category": q.category,
                "difficulty": q.difficulty,
                "tags": q.tags,
            })

        with open(self._questions_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
