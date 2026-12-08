"""
答案生成（固定上下文）

这是本次重构最核心的一处修复。

原实现的问题：
    生成走 engine.query() —— MiniRAG 内部自己检索、自己拼上下文；
    校验走 hybrid_search —— 另一套检索、另一批片段。
    结果是"用 A 卷答题，用 B 卷判分"，faithfulness 分数再漂亮也没有意义。

现在的做法：
    检索只做一次，把融合后的 chunks 显式传给生成器，
    生成器只用这批 chunks 拼 prompt。
    → 生成上下文 == 校验上下文，校验才有意义，引用也才能指回具体片段。

代价与权衡：
    放弃 MiniRAG 内置的 answer 生成（它的上下文拼接策略对我们不透明），
    换来上下文可控、可引用、可校验。检索内核仍然是 MiniRAG。
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable, Sequence

# LLM 调用签名：async (messages, temperature, max_tokens) -> str
LLMCall = Callable[..., Awaitable[str]]

SYSTEM_PROMPT = """你是一个严谨的企业知识库问答助手。

硬性规则：
1. 只能使用【参考资料】中明确陈述的事实作答，不得引入外部知识。
2. 不得做估算、推算、跨文档拼接推理。资料没有就直接说没有。
3. 数字、日期、专有名词必须与资料完全一致，不得四舍五入或改写。
4. 每个结论后用 [编号] 标注来源，编号对应参考资料前的方括号数字。
5. 若资料不足以回答，只回复：资料中未找到相关信息。
6. 回答使用中文，简洁，控制在 200 字以内，不要重复问题。"""

USER_TEMPLATE = """【参考资料】
{context}

【问题】
{question}

请基于上述资料回答。"""


def format_context(chunks: Sequence[dict], max_chars: int = 6000) -> tuple[str, list[dict]]:
    """
    把片段渲染成带编号的上下文。

    返回 (context_text, used_chunks)。used_chunks 是真正被放进去的片段，
    生成和校验都以它为准——避免"校验了 6 条、实际只用了 3 条"这种错位。
    """
    used: list[dict] = []
    blocks: list[str] = []
    total = 0

    for chunk in chunks:
        text = (chunk.get("text") or "").strip()
        if not text:
            continue
        idx = len(used) + 1
        source = chunk.get("source") or "未知来源"
        block = f"[{idx}] 来源：{source}\n{text}"

        if total + len(block) > max_chars and used:
            break

        blocks.append(block)
        used.append(chunk)
        total += len(block) + 2

    return "\n\n".join(blocks), used


class AnswerGenerator:
    """基于固定片段生成答案。不做检索，也不做校验。"""

    def __init__(self, llm_call: LLMCall, max_context_chars: int = 6000):
        self._llm_call = llm_call
        self.max_context_chars = max_context_chars

    async def agenerate(
        self,
        question: str,
        chunks: Sequence[dict],
        history: Sequence[dict] | None = None,
        extra_instruction: str = "",
    ) -> dict[str, Any]:
        """
        生成答案。

        extra_instruction: 重试时追加的纠正指令（例如"上一次回答中的数字不在资料里，
        请只引用资料原文数字"），让第二次生成真的不一样，而不是同一 prompt 重采样。
        """
        context, used = format_context(chunks, self.max_context_chars)
        if not used:
            return {
                "answer": "资料中未找到相关信息。",
                "used_chunks": [],
                "status": "no_context",
                "gen_ms": 0,
            }

        system = SYSTEM_PROMPT
        if extra_instruction:
            system = f"{system}\n\n【本次额外要求】\n{extra_instruction}"

        messages: list[dict] = [{"role": "system", "content": system}]

        # 多轮：只带最近若干条，且不带历史里的检索片段（避免上下文膨胀）
        for turn in (history or [])[-6:]:
            role = turn.get("role")
            content = (turn.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:1000]})

        messages.append(
            {
                "role": "user",
                "content": USER_TEMPLATE.format(context=context, question=question),
            }
        )

        t0 = time.perf_counter()
        try:
            answer = await self._llm_call(messages, temperature=0.2, max_tokens=1024)
            status = "ok"
        except Exception as e:  # noqa: BLE001
            # 必须落堆栈：这个 except 会把任何异常压成一句「生成失败：NameError」，
            # 然后被下游当成「答案没通过校验」→ 重检索 → 最终以
            # refusal_exhausted（资料不足）返回给用户。
            # 也就是说真实的代码 bug 会被伪装成「知识库里没有这个信息」，
            # 没有堆栈根本查不出来（ADR-039 里插桩漏 import 就这么演过一次）。
            from .logging_config import get_logger

            get_logger().exception("LLM 生成失败（已按 error 状态返回）")
            answer = f"生成失败：{type(e).__name__}"
            status = "error"

        return {
            "answer": (answer or "").replace("\r", "").strip(),
            "used_chunks": used,
            "status": status,
            "gen_ms": int((time.perf_counter() - t0) * 1000),
        }
