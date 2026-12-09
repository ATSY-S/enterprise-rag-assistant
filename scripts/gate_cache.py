#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
门禁脚本的公共小工具（纯标准库，不引第三方依赖）。

为什么需要清缓存
----------------
UI 门禁断言的是「一条查询跑完完整链路」时的表现：

    verify_thought_chain   —— 思考链里必须出现 混合检索 / 生成回答 / 逐句校验
    verify_qa_states       —— 拒答/低可信/部分覆盖三种状态
    verify_citations       —— 引用角标、来源面板
    verify_progressive     —— 正文必须早于可信度出现（差 ≥300ms）

命中缓存时链路只剩一个 `cache` 步骤、正文与可信度同时到达——这些断言会全红，
但功能并没有坏。所以这些脚本必须先制造一个确定性起点：清空缓存。

为什么不用「换一个问题」来绕：换问题就换了检索结果与答案，
门禁就不再验证原来那条路径了；改问题比清缓存错得更远。

为什么不用 http_proxy 环境：本机 127.0.0.1 走代理会直接连不上，
所以显式给一个空 ProxyHandler（踩过 WinError 10061，见 README 的排错记录）。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request


def _opener() -> urllib.request.OpenerDirector:
    # 空 ProxyHandler = 明确不使用任何代理，忽略 HTTP(S)_PROXY 环境变量
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def login(base: str, user: str = "admin", password: str = "demo1234",
          timeout: float = 10.0) -> str:
    data = urllib.parse.urlencode({"username": user, "password": password}).encode()
    req = urllib.request.Request(
        f"{base.rstrip('/')}/api/auth/login",
        data=data,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with _opener().open(req, timeout=timeout) as r:
        payload = json.load(r)
    token = payload.get("access_token")
    if not token:
        raise RuntimeError("登录成功但响应里没有 access_token")
    return token


def clear_cache(base: str, user: str = "admin", password: str = "demo1234",
                kb_id: str | None = None, timeout: float = 10.0) -> int:
    """清空答案缓存（可只清某个库），返回清掉的条目数。"""
    base = base.rstrip("/")
    token = login(base, user, password, timeout)
    body = json.dumps({"kb_id": kb_id} if kb_id else {}).encode()
    req = urllib.request.Request(
        f"{base}/api/cache/clear",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    with _opener().open(req, timeout=timeout) as r:
        payload = json.load(r)
    return int(payload.get("data", {}).get("cleared", 0))


def try_clear_cache(base: str, **kwargs) -> str:
    """清缓存但绝不因此中断门禁（缓存清不掉是提示，不是失败）。"""
    try:
        n = clear_cache(base, **kwargs)
        return f"已清空答案缓存 {n} 条"
    except Exception as e:  # noqa: BLE001
        return f"清缓存失败（可能命中缓存，结果需自行判断）：{e}"
