"""算法桥：把 ``algorithm/unipus_algorithm`` 以「可选增强」的方式接进上游。

为什么要有这一层
    上游主程序是 1.8 万行单文件 + PyInstaller 打包，任何一处直接 ``import``
    算法包都会让「包里少一个文件」变成「整个程序起不来」。所以所有接线都走这里：
    **能被 import 就一定不抛，包缺席时每个函数回 None，调用方照老逻辑跑。**

三条硬约定
    1. 本模块只用标准库；对 ``unipus_algorithm`` 的 import 包在 try 里，失败就
       ``HAS_ALGO = False`` 并把原因记在 ``ERROR`` 里；
    2. 每个 ``xxx()`` 都是「翻译 + 调用」，**不复制任何算法**；
    3. 回 ``None`` / 空集 = 我用不上，调用方必须自己回落到上游原实现
       （本层绝不返回「猜出来的答案」）。

查找算法包的顺序
    1. 环境变量 ``UNIPUS_ALGO_DIR`` 指向的目录；
    2. 本文件所在包的上 1/2/3 级目录下的 ``algorithm/``
       （源码树里是 ``10-unipus-helper/_refs/<repo>/unipus_helper/algo_bridge.py``，
       算法包在 ``10-unipus-helper/algorithm/``，正好差三级）。
"""

from __future__ import annotations

import os
import sys
from typing import Any, List, Optional, Sequence, Set, Tuple

_ERROR = ""
_ALGO_DIR = ""
_PKG = None            # type: Any

model = None           # type: Any
text = None            # type: Any
adapter = None         # type: Any
official = None        # type: Any
accuracy = None        # type: Any
listening = None       # type: Any
schedule = None        # type: Any

HAS_ALGO = False

_HERE = os.path.dirname(os.path.abspath(__file__))

# 上游 q_type 名字（QuestionType 枚举）与 accuracy_control 里 state["kind"] 的取值，
# 两张表放在桥里而不是算法包里：算法包不该知道上游的枚举名。
_KIND_BY_STATE = {
    "single_choice": "single",
    "multiple_choice": "multi",
    "true_false": "tf",
    "sorting": "sorting",
    "letter_blanks": "fill",
    "text_blanks": "fill",
    "link_match": "pairs",
    "dropdown": "dropdown",
}


def _candidate_dirs() -> List[str]:
    dirs: List[str] = []
    env = os.environ.get("UNIPUS_ALGO_DIR", "")
    if env:
        dirs.append(os.path.abspath(env))
    for up in (1, 2, 3):
        dirs.append(os.path.abspath(os.path.join(_HERE, *([os.pardir] * up), "algorithm")))
    return dirs


def _adopt(pkg: Any, where: str) -> bool:
    """把一个已经 import 成功的算法包挂到模块级名字上；不完整就记原因并放弃。"""
    global _ERROR, _ALGO_DIR, _PKG, HAS_ALGO
    global model, text, adapter, official, accuracy, listening, schedule, submit_pacer, submit_ack, protocol
    global videotag, completion_lib, _PROGRESS

    missing = dict(getattr(pkg, "MISSING", {}) or {})
    if missing:
        # 核心模块缺一个就不用（缺 accuracy 之类会让整条决策链失效）
        _ERROR = "算法包不完整：" + "；".join(f"{k} 缺失（{v}）" for k, v in missing.items())
        return False
    _PKG = pkg
    model = pkg.model
    text = pkg.text
    adapter = pkg.adapter
    official = pkg.official
    accuracy = pkg.accuracy
    listening = pkg.listening
    schedule = pkg.schedule
    submit_pacer = getattr(pkg, "submit_pacer", None)
    submit_ack = getattr(pkg, "submit_ack", None)
    protocol = getattr(pkg, "protocol", None)
    videotag = getattr(pkg, "videotag", None)
    completion_lib = getattr(pkg, "completion", None)
    _PROGRESS = None
    _ALGO_DIR = where
    HAS_ALGO = True
    return True


def reload() -> bool:
    """（重新）尝试加载算法包；返回 ``HAS_ALGO``。测试与排障用。"""
    global _ERROR, _ALGO_DIR, _PKG, HAS_ALGO
    global model, text, adapter, official, accuracy, listening, schedule, submit_pacer, submit_ack, protocol
    global videotag, completion_lib, _PROGRESS

    _ERROR = ""
    _ALGO_DIR = ""
    _PKG = None
    model = text = adapter = official = accuracy = listening = schedule = None
    submit_pacer = submit_ack = protocol = videotag = None
    completion_lib = None
    _PROGRESS = None
    HAS_ALGO = False

    for path in _candidate_dirs():
        if not os.path.isdir(os.path.join(path, "unipus_algorithm")):
            continue
        try:
            if path not in sys.path:
                sys.path.insert(0, path)
            import unipus_algorithm as pkg  # noqa: PLC0415 - 故意延迟到运行时
        except Exception as exc:            # pragma: no cover - 只在装坏时走到
            _ERROR = f"{type(exc).__name__}: {exc}"
            continue
        if _adopt(pkg, path):
            return True
        continue

    # 打包版（PyInstaller）里磁盘上没有 algorithm/ 目录：算法层是作为子包打进的 PYZ
    # （构建脚本 ``scripts/build_exe.ps1`` 里 --collect-submodules unipus_algorithm），
    # 直接 import 就能拿到。这条路只在「目录全部找不到」时才试，源码树里走不到，
    # 所以源码调试时的行为一个字都没变。
    if getattr(sys, "frozen", False):
        try:
            import unipus_algorithm as bundled  # noqa: PLC0415 - 打包版内置
        except Exception as exc:               # pragma: no cover - 打包漏了才走到
            _ERROR = f"打包版内置算法包导入失败：{type(exc).__name__}: {exc}"
            return False
        return _adopt(bundled, "打包内置")

    return False


def describe() -> str:
    """一行状态，给日志用。"""
    if HAS_ALGO:
        return f"算法层已接入（{_ALGO_DIR}，v{getattr(_PKG, '__version__', '?')}）"
    if _ERROR:
        return f"算法层未接入：{_ERROR}"
    return "算法层未接入（没找到 algorithm/unipus_algorithm 目录）"


# --------------------------------------------------------------------------- #
# 1. 官方答案接口的三个纯函数（对应 answer_api.py 的同名函数）
# --------------------------------------------------------------------------- #
def build_token(open_id: str = "", *, secret: Optional[str] = None,
                issuer: Optional[str] = None, expires_ms: Optional[int] = None,
                now: Optional[float] = None) -> Optional[str]:
    if not HAS_ALGO:
        return None
    try:
        kwargs = {}
        if secret is not None:
            kwargs["secret"] = secret
        if issuer is not None:
            kwargs["issuer"] = issuer
        if expires_ms is not None:
            kwargs["ttl_ms"] = int(expires_ms)
        if now is not None:
            kwargs["now_ms"] = float(now) * 1000.0
        return official.build_token(open_id, **kwargs)
    except Exception:
        return None


def parse_player_url(url: str) -> Optional[Tuple[str, str]]:
    if not HAS_ALGO or not url:
        return None
    try:
        instance, task_id = official.parse_player_url(str(url))
        return str(instance), str(task_id)
    except Exception:
        return None


def decrypt_answers(data: str, k: str) -> Optional[List[dict]]:
    """解出大题数组；解不开回 None（调用方会用上游实现再抛一次，保错误文案一致）。"""
    if not HAS_ALGO or not isinstance(data, str) or not k:
        return None
    try:
        payload = _PKG.aes_ecb.unipus_decrypt_json(data, str(k))
        return payload if isinstance(payload, list) else None
    except Exception:
        return None


def aes_ecb_decrypt(data: bytes, key: bytes) -> Optional[bytes]:
    """给「没有 pycryptodome 时的 load_aes 兜底」用的裸 ECB 解密（不剥填充）。"""
    if not HAS_ALGO:
        return None
    try:
        return _PKG.aes_ecb.aes_ecb_decrypt(bytes(data), bytes(key))
    except Exception:
        return None


def aes_available() -> bool:
    """算法包的 AES 实现是否可信（跑一遍 FIPS-197 向量）。"""
    if not HAS_ALGO:
        return False
    try:
        return bool(_PKG.aes_ecb.self_check())
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# 2. 页面对齐（对应 _answer_api_align）
# --------------------------------------------------------------------------- #
def align_answers(questions: Sequence[Any], items: Sequence[Any],
                  group_index: Optional[int] = None,
                  threshold: Optional[float] = None,
                  ) -> Optional[Tuple[int, List[List[str]]]]:
    """在官方答案的「大题」里为这一页的题目挑一段，返回 ``(大题下标, 每题答案)``。

    ``items`` 是 ``answer_api`` 里那份**原始大题数组**（``provider.items``），
    必须给原始数组而不是扁平列表：按页面空数去切扁平列表，等于用「我以为的对齐」
    去验证对齐，错位就永远纠不回来。

    返回的 ``每题答案`` 是 ``List[List[str]]``，与上游 ``_answer_api_convert``
    的入参同形；**没通过阈值或形状不符就回 None**，调用方回落数量对齐。
    """
    if not HAS_ALGO or not questions or not items:
        return None
    try:
        index = 0 if group_index is None else max(0, int(group_index))
        group = adapter.to_group(list(questions), index=index)
        _, buckets = official.decode_buckets(list(items))
        buckets = [bucket for bucket in buckets if bucket]
        if not buckets:
            return None
        kwargs = {} if threshold is None else {"threshold": float(threshold)}
        results = official.align_page([group], buckets, **kwargs)
        for result in results:
            if not result.accepted:
                continue
            values = [list(chunk or []) for chunk in (result.values or [])]
            if not values or any(not chunk for chunk in values):
                return None
            return int(result.candidate_index), values
        return None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 3. 选项匹配（对应 _match_to_option 的前置）
# --------------------------------------------------------------------------- #
def match_option_index(answer: str, options: Sequence[str],
                       fuzzy: bool = True) -> Optional[int]:
    """模型自由文本答案 → 选项下标；认不出回 None。"""
    if not HAS_ALGO or not answer or not options:
        return None
    try:
        texts = [str(opt) for opt in options]
        question = model.Question(index=0, kind=model.KIND_SINGLE, prompt="", options=texts)
        letter = question.letter_of(str(answer), fuzzy=fuzzy)
        if not letter:
            return None
        idx = ord(letter) - 65
        return idx if 0 <= idx < len(texts) else None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 4. 目标正确率（对应 plan_wrong_indices / apply_to_items）
# --------------------------------------------------------------------------- #
def plan_wrong_kinds(kinds: Sequence[str], target: Any, rng: Any = None,
                     max_consecutive: int = 2) -> Optional[Set[int]]:
    """按「原子答案项」的题型规划该错哪几个（下标对应传入的 ``kinds``）。"""
    if not HAS_ALGO or not kinds:
        return None
    try:
        questions = []
        for i, kind in enumerate(kinds):
            questions.append(model.Question(index=i,
                                            kind=_KIND_BY_STATE.get(str(kind), model.KIND_FILL),
                                            prompt="", options=[]))
        plan = accuracy.plan_wrong(questions, target, rng=rng,
                                   max_consecutive=int(max_consecutive))
        return set(int(i) for i in plan.indices)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 5. 听力排序（对应 _reorder_sorting_by_transcript）
# --------------------------------------------------------------------------- #
def reorder_by_transcript(option_texts: Sequence[str],
                          transcript: Optional[str]) -> Optional[List[int]]:
    """按转写里的出现顺序给选项下标重排；证据不足回 None。"""
    if not HAS_ALGO or not option_texts or not transcript:
        return None
    try:
        perm = listening.order_by_transcript([str(t) for t in option_texts], str(transcript))
        perm = [int(i) for i in (perm or [])]
        if sorted(perm) != list(range(len(option_texts))):
            return None
        if perm == list(range(len(option_texts))):
            return None          # 原序：没有信息量，别让调用方空打一行日志
        return perm
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 6. 阅读材料重合度（对应 _text_overlap）
# --------------------------------------------------------------------------- #
def overlap(reference: Set[str], text_body: str) -> Optional[float]:
    """``reference`` 里的词有多少出现在 ``text_body`` 里（0~1）。

    与上游 ``_text_overlap`` 的区别：上游的 token 正则只认 ``[A-Za-z]{5,}``，
    中文材料永远算 0 —— 中文阅读材料的「这段是不是本题出处」判断一直失效。
    这里用算法包的切词（英文按词、中文按字），中英都能算。
    """
    if not HAS_ALGO or not reference:
        return None
    try:
        from unipus_algorithm.text import tokens  # noqa: PLC0415
        body = set(tokens(str(text_body or ""), drop_stopwords=False))
        if not body:
            return 0.0
        hits = sum(1 for word in reference if word in body)
        return hits / max(1, len(reference))
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 7. 新增能力：课时分配（上游没有对应实现）
# --------------------------------------------------------------------------- #
def allocate(minutes: float, nodes: Sequence[dict],
             jitter: float = 0.15, rng: Any = None) -> Optional[List[Tuple[str, float]]]:
    """按总时长给每个课时节点分秒数，返回 ``[(节点名, 秒), ...]``。

    ``nodes`` 每项：``{"node": str, "title": str, "kind": "video"|"read",
    "duration": 秒, "required": 秒, "weight": 相对权重}``。
    """
    if not HAS_ALGO or not nodes or minutes <= 0:
        return None
    try:
        built = []
        for i, spec in enumerate(nodes):
            node_id = str(spec.get("node") or spec.get("url") or f"node-{i}")
            built.append(model.NodeTask(
                node=node_id,
                title=str(spec.get("title") or ""),
                kind=str(spec.get("kind") or "read"),
                duration=float(spec.get("duration") or 0.0),
                required=float(spec.get("required") or 0.0),
                weight=float(spec.get("weight") or 1.0),
                order=i,
            ))
        plan = schedule.allocate(built, float(minutes) * 60.0, jitter=float(jitter), rng=rng)
        return [(slot.node, float(slot.seconds)) for slot in plan.slots]
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 8. 新增能力：提交节流（协议层实测的限流窗口）
# --------------------------------------------------------------------------- #
_PACER = None


def _pacer():
    """惰性建一个全进程共用的节流器（失败回 None，调用方照旧不等）。

    ``UNIPUS_PACER_DRY=1`` 时进 dry-run（一律不等）—— 单测与离线自检用它，
    免得一条"提交被限流"的用例真的睡 90 秒。
    """
    global _PACER
    if _PACER is not None:
        return _PACER
    if not HAS_ALGO:
        return None
    try:
        dry = os.environ.get(getattr(submit_pacer, "DRY_RUN_ENV", "UNIPUS_PACER_DRY")) == "1"
        _PACER = submit_pacer.SubmitPacer(dry_run=dry)
    except Exception:
        _PACER = None
    return _PACER


def pacer_reset() -> None:
    """丢掉当前节流器（下一个 ``pacer_wait`` 会重建）。测试与排障用。"""
    global _PACER
    _PACER = None


def pacer_wait(kind: str = "") -> Optional[dict]:
    """这一次提交前该等多久：``{"wait": 秒, "reason": 文案, "blocked": bool}``。"""
    pacer = _pacer()
    if pacer is None:
        return None
    try:
        pace = pacer.next_wait(kind or None)
        return pace.as_dict()
    except Exception:
        return None


def pacer_note_sent() -> bool:
    """记一次真的发出提交。"""
    pacer = _pacer()
    if pacer is None:
        return False
    try:
        pacer.note_sent()
        return True
    except Exception:
        return False


def pacer_note_ack(ack: Any = None) -> Optional[int]:
    """记平台回包：``"ok"`` 清零；``600001`` / ``600002`` 累加并返回该码。"""
    pacer = _pacer()
    if pacer is None:
        return None
    try:
        return pacer.note_ack(ack)
    except Exception:
        return None


def pacer_stats() -> Optional[dict]:
    pacer = _pacer()
    if pacer is None:
        return None
    try:
        return pacer.stats()
    except Exception:
        return None

reload()


# ------------------------------------------------------------------ 视频打点（协议直报）

def videotag_plan(duration, per_frame=10):
    """出「整段 playPoint」的帧（纯逻辑）；算法层缺失时回空表。"""
    if videotag is None:
        return {"frames": [], "coverage": 0.0, "ok": False, "note": "算法层缺失"}
    try:
        return videotag.plan(float(duration), per_frame=int(per_frame))
    except Exception as exc:
        return {"frames": [], "coverage": 0.0, "ok": False,
                "note": "%s: %s" % (type(exc).__name__, exc)}


def videotag_packets(open_id, course_id, task_id, src, duration, per_frame=10):
    """把整段帧拼成 Socket.IO 包（`42/ucourse_videotag,<i>[...]`）。"""
    if videotag is None:
        return []
    plan_ = videotag_plan(duration, per_frame=per_frame)
    out = []
    for i, pts in enumerate(plan_.get("frames") or []):
        out.append(videotag.packet(i, videotag.event(open_id, course_id, task_id, src, pts)))
    return out


# ------------------------------------------------------------------ 完成度与剩余时间

_PROGRESS = None


def progress_reset(total):
    """开一批任务：把完成度记到 0 并记住总数。"""
    global _PROGRESS
    if completion_lib is None:
        _PROGRESS = None
        return False
    try:
        _PROGRESS = completion_lib.Progress(int(total))
        return True
    except Exception:
        _PROGRESS = None
        return False


def progress_note(index, status, total=None):
    """记一项结果，回一行「完成度 x/y，还需约 …」。算法层缺失时回空串。"""
    global _PROGRESS
    if completion_lib is None:
        return ""
    try:
        if _PROGRESS is None:
            if total is None:
                return ""
            _PROGRESS = completion_lib.Progress(int(total))
        _PROGRESS.observe(int(index), str(status or ""))
        return _PROGRESS.line()
    except Exception:
        return ""


def progress_summary():
    if completion_lib is None or _PROGRESS is None:
        return None
    try:
        return _PROGRESS.summary()
    except Exception:
        return None
