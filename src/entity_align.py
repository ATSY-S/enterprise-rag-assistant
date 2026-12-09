"""
实体级比对（Entity-level Alignment）：防「长句里换掉一个名字」

## 为什么需要（ADR-052 的补丁）

`src/cite_align.py` 的覆盖率是**字符二元组比例**。它有个几何上的弱点：断言越长，
换掉一个两字名词的占比越小。

    原文：研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层
    答案：研发部负责人为王五，编制 25 人，办公地点在北京总部 5 层

两条断言只差 2 个二元组（「李四」→「王五」），27 个二元组里错 2 个，
覆盖率 0.926 ≥ 0.85 → **放过**。数字门槛也拦不住：25 和 5 都真的在原文里。

这不是覆盖率调参能解决的。0.95 能挡住这句，但同一套语料里「表格被口述成句子」
的正常答案覆盖率只有 0.84（见 cite_align 的注释）——阈值往上提，先被拦下的是
正确的那批。

问题不在「覆盖率算得准不准」，而在**覆盖率压根不是在量「主语还是不是同一个」**。
年报场景最致命的错误恰好是主语错位：净利润被写成营收、李四被写成王五、
上海分公司被写成杭州分公司。

## 判据

断言里的**每一个实体**，都必须能在被引片段里找到（同名，或其别名）。

两条路抽实体，都不引入模型依赖：

1. **后缀实体**（`extract_entities`）：中文机构/组织名几乎总以固定词收尾
   （部 / 组 / 中心 / 分公司 / 委员会 / 实验室 / 平台 / 系统）。用后缀定位，
   向前最多扩 6 个汉字作前缀，得到「星辰科技股份有限公司」「成都研发分中心」
   「平台组」这类结构。命中判定是**子串**（抹掉标点后比对），所以
   「上海（分公司）」与「上海分公司」等价。

2. **槽位差分**（`slot_swaps`）：人名、地名没有后缀，规则抽不出来。
   但它们不需要被「认出来」——只需要知道「这个位置换了东西」。
   把断言和原文的**同一句话**做序列对齐，`replace` 出来且 ≥2 个实字的块
   就是被换掉的那个词。

   只能在单句上做。整条片段上做差分会把「表格行被拼成一句」的排版差异
   全算成替换，误报率高到不能用——调用方先用覆盖率找出最佳匹配句，
   再决定要不要差分（见 cite_align 里的 `_SLOT_MIN_SIM`）。

## 为什么不用 NER 模型

- **依赖代价**：HanLP / bert-base-chinese-NER 200~400MB，单句 30~100ms。
  这个模块存在的意义是替代 800ms 的 NLI，引入模型就等于把「规则层零成本」
  变成「规则层有模型」，收益立刻打对折；
- **跨环境一致性**：本项目已经因为 jieba 是可选依赖吃过一次亏——
  同一个答案在不同环境得到不同判定（见 claim_router 顶部注释）。实体判定
  决定「要不要校验」，绝不能依赖可选依赖；
- **召回够用**：本类语料的实体有强后缀，后缀驱动就能覆盖机构和部门；
  剩下的人名交给差分。

## 方向

判据是「**必须命中**」，没命中就回 NLI。误报的代价是一次 800ms 的 NLI，
漏判的代价是一条错答案被判成 supported。方向不能反。

`method` 仍是 `cite_align`（实体比对是它的一部分），但 `details.align`
会带上 `entity` 字段，写明是哪条断言、哪个实体对不上。
"""

from __future__ import annotations

import json
import os
import re
from difflib import SequenceMatcher
from typing import Iterable, Sequence

from .claim_router import FUNC_CHARS

# ------------------------------------------------------------------ 后缀

# 长后缀在前：`_match_suffix` 取第一个命中，保证「股份有限公司」不被「公司」截断
_SUFFIXES: tuple[str, ...] = (
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "分公司",
    "子公司",
    "股东大会",
    "董事会",
    "监事会",
    "委员会",
    "研究院",
    "研究所",
    "实验室",
    "事业部",
    "分中心",
    "办事处",
    "办公室",
    "知识库平台",
    "数据中台",
    "中间件",
    "平台",
    "中台",
    "盒子",
    "系统",
    "引擎",
    "中心",
    "总部",
    "公司",
    "集团",
    "银行",
    "医院",
    "大学",
    "学院",
    "协会",
    "联盟",
    "部",
    "组",
    "局",
    "厅",
    "院",
    "校",
    "厂",
    "店",
)
_SUFFIXES_BY_LEN = tuple(sorted(_SUFFIXES, key=len, reverse=True))

# 前缀最多扩 8 个汉字：「企业级智能计算实验室」的前缀是「企业级智能计算」7 字。
# 再长就会跨越词界——靠 `_BOUNDARY` 兜住，不靠这个上限
_MAX_PREFIX = 8

# 前缀扩展的边界字：遇到这些字说明前面是另一个短语，不是机构名的一部分。
# 标点与空白本来就是天然边界——**抽取必须在原始文本上跑**，
# 不能先抹标点：`研发部、产品部、测试部` 抹完会连成 `研发部产品部测试部`，
# 每个「部」再向前扩 6 字，就抽出 `部产品部测试部` 这种东西（实测踩过）。
_BOUNDARY = set(
    "的了着过是为把被将对与和及或而之其且以于由从就也还又更很共占按所等每各该本此这那"
    "含在设有系属即"
)

# 只有后缀、没有前缀的词是泛称，不当实体（「公司如何如何」「设有分公司」）。
# 后缀本身就属于这一类，所以下面只需列「不是后缀、但看起来像机构」的词。
_STOP_ENTITIES = {"内部", "外部", "全部", "部分", "局部", "干部", "成员"}

# 「部」后面跟「门」就是「部门」，不是机构名的收尾（「一级部门」「该部门」）
_SUFFIX_NOT_ORG = {"部": "门"}

_NOISE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


def _is_cjk(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _flat(text: str) -> str:
    """抹掉标点空白：让「上海（分公司）」与「上海分公司」落在同一个串上。"""
    return _NOISE.sub("", text or "")


def _match_suffix(s: str, i: int) -> str:
    for suf in _SUFFIXES_BY_LEN:
        if s.startswith(suf, i):
            return suf
    return ""


def _is_generic(name: str) -> bool:
    """
    纯泛称 / 泛称 + 纯后缀，都不当实体。

    「内部平台」是「内部」+「平台」（后者本身是后缀）；
    「内部审计部」是真机构，不能因为这个前缀被丢掉。
    """
    if name in _SUFFIXES or name in _STOP_ENTITIES:
        return True
    for word in _STOP_ENTITIES:
        if name.startswith(word):
            rest = name[len(word) :]
            if not rest or rest in _SUFFIXES:
                return True
    return False


def extract_entities(text: str) -> list[str]:
    """
    后缀驱动的实体抽取，按出现顺序去重。

    不追求「所有名词」：只抽能确定是机构/组织的那一批。
    抽不到的（人名、地名、产品代号）交给 `slot_swaps`。

    在**原始文本**上跑（标点就是边界），只有命中比对才抹标点。
    """
    s = text or ""
    out: list[str] = []
    seen: set[str] = set()
    i = 0
    n = len(s)
    while i < n:
        suf = _match_suffix(s, i)
        if not suf or s.startswith(_SUFFIX_NOT_ORG.get(suf, "\0"), i + len(suf)):
            i += 1
            continue
        start = i
        while start > 0 and (i - start) < _MAX_PREFIX:
            ch = s[start - 1]
            if not _is_cjk(ch) or ch in _BOUNDARY:
                break
            start -= 1
        name = s[start : i + len(suf)]
        i += len(suf)
        # 纯后缀（prefix 为空）= 泛称：「设有分公司」「该委员会」
        if len(name) < 3 or _is_generic(name):
            continue
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


# ------------------------------------------------------------------ 别名

# 默认别名组：同组内任意两个写法视为同一个实体。
#
# 这是**随仓库样例语料提供**的默认表。换语料时用 `ENTITY_ALIAS_FILE` 指一个
# JSON（{"groups": [["全称", "简称"], ...]}）覆盖它——别名是业务知识，
# 不该硬编码在源码里，但完全没有默认表的话这个模块在样例上跑不出效果。
DEFAULT_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("星辰科技股份有限公司", "星辰科技", "本公司"),
    ("星图知识库平台", "星图"),
    ("星链数据中台", "星链"),
    ("星云边缘盒子", "星云"),
    ("成都研发分中心", "研发分中心"),
    ("财务管理部", "财务部"),
    ("人力资源部", "人力部"),
    ("技术研发中心", "研发中心"),
)


def build_alias_map(groups: Iterable[Sequence[str]] | None = None) -> dict[str, list[str]]:
    """
    实体 → 它的所有等价写法（含自己）。

    只做「放宽」不做「收紧」：命中判定是「任一写法在片段里出现」，
    所以加别名永远不会让一条本来能过的断言变成不过。
    """
    table: dict[str, list[str]] = {}
    for group in groups if groups is not None else DEFAULT_ALIAS_GROUPS:
        forms = [f for f in group if f]
        if len(forms) < 2:
            continue
        for f in forms:
            bucket = table.setdefault(f, [f])
            for other in forms:
                if other not in bucket:
                    bucket.append(other)
    return table


def load_alias_file(path: str) -> list[list[str]]:
    """读 `{"groups": [["全称", "简称"], ...]}`。文件不存在/格式不对 → 空表。"""
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    groups = data.get("groups") if isinstance(data, dict) else data
    if not isinstance(groups, list):
        return []
    return [
        [str(x) for x in g if isinstance(x, (str, int)) and str(x)]
        for g in groups
        if isinstance(g, (list, tuple))
    ]


def _forms_of(entity: str, alias_map: dict[str, list[str]]) -> list[str]:
    forms = alias_map.get(entity)
    if not forms:
        return [entity]
    return forms if entity in forms else [entity, *forms]


# ------------------------------------------------------------------ 两条判据


def missing_entities(
    claim: str,
    span: str,
    alias_map: dict[str, list[str]] | None = None,
) -> list[str]:
    """
    断言里的后缀实体，逐个到片段里找。找不到的返回（最多 5 条）。

    「找不到」= 断言里的写法、以及它的所有别名，都不是片段的子串。
    子串而不是等值：片段里写「上海（分公司）」，抹掉标点后就是「上海分公司」。
    """
    alias_map = alias_map or {}
    span_flat = _flat(span).lower()
    out: list[str] = []
    for ent in extract_entities(claim):
        forms = _forms_of(ent, alias_map)
        if not any(_flat(f).lower() in span_flat for f in forms):
            out.append(ent)
    return out[:5]


# 差分只在「同一句话」上做。调用方先按覆盖率挑出最佳匹配句，
# 低于这个相似度说明片段里根本没有对应句（表格/列表被压缩成一句话），
# 这时差分出来的全是对齐噪声
SLOT_MIN_SIM = 0.7


def slot_swaps(
    claim: str,
    sentence: str,
    full_span: str | None = None,
    min_len: int = 2,
) -> list[dict]:
    """
    断言与原文同一句做序列对齐，取出「断言写 X、原文对应位置是 Y」的替换块。

    抓的是 `replace` 而不是 `insert`/`delete`：
    - insert（断言多了「该公司」「在」这类连接词）= 正常改写，不是错误；
    - delete（断言少了成分）= 压缩重述，覆盖率判据已经在管；
    - replace（同一位置的字被换掉）= 唯一一种「说的是另一件事」。

    两条豁免，都是实测踩出来的：

    1. 块里剔掉功能字后仍要 ≥ `min_len` 个实字——「营收」→「营业收入」这种
       简称展开只差 1 个实字；
    2. 块在**整条被引片段**里出现过就不报（`full_span`）。语序调整会造出
       「负责」对「负责人为」这种 replace 块，那个词原文明明有，不是编造。
       不豁免的话，「研发部由李四负责」这种完全正确的改写会被判成换名。
    """
    a = _flat(claim)
    b = _flat(sentence)
    if not a or not b:
        return []
    span_flat = _flat(full_span) if full_span else ""

    out: list[dict] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "replace":
            continue
        seg = a[i1:i2]
        core = "".join(ch for ch in seg if ch not in FUNC_CHARS and not ch.isdigit())
        if len(core) < min_len:
            continue
        if span_flat and seg in span_flat:
            continue
        # 左右两侧都没有可对齐的上下文 → 整句都不一样，差分没有指向性，
        # 交给覆盖率判据（它本来就是为这种情况设计的）
        if i1 < 2 and (len(a) - i2) < 2:
            continue
        replaced = b[j1:j2]
        # 原文侧被换成了一个远长于断言侧的块 → 不是「同一个位置换了个词」，
        # 是对齐错位（断言里的后半句在原文里根本没对上）。这种交给覆盖率
        if len(replaced) > len(seg) * 3 + 4:
            continue
        out.append({"claim": seg, "span": replaced or "（无）"})
    return out[:5]
