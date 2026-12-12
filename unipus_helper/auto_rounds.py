"""无人值守「多轮续跑」的纯逻辑。

为什么需要它
------------
``--auto=all`` 跑一轮只处理「扫描那一刻选中的任务」。实测一门课 122 项任务，
一轮跑 35 分钟能完成 27%，之后进程就按 ``--auto-exit`` 退出了；剩下的 89 项要么
再手动来一次，要么写成 ``while true`` 的死循环（第一轮就 0 进展时会一直空转）。

这里把「要不要再来一轮」做成可测的纯函数：**本轮确有新增完成**、**还有待处理任务**、
**没到轮数上限**，三条同时成立才续跑。任何一条不成立就带着原因停下，原因直接进日志。

调用方（``UnipusAI_Helper.py`` 的 ``_arm_auto_runner``）只负责喂数字与执行动作。
"""

from __future__ import annotations

DEFAULT_ROUNDS = 1
MAX_ROUNDS_LIMIT = 20


def parse_rounds(value, default=DEFAULT_ROUNDS):
    """把命令行/环境变量的轮数翻成 1..20 的整数，认不出回 ``default``。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    try:
        rounds = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if rounds < 1:
        return 1
    if rounds > MAX_ROUNDS_LIMIT:
        return MAX_ROUNDS_LIMIT
    return rounds


def next_round(*, rounds_done, max_rounds, completed_delta, pending):
    """判断跑完一轮之后要不要接着跑。

    参数
    ----
    rounds_done
        已经跑完的轮数（第一轮跑完时传 1）。
    max_rounds
        ``--auto-rounds`` 给的上限，至少 1。
    completed_delta
        本轮新增「已完成」的任务数；0 或负数说明这一轮什么都没做成。
    pending
        界面上还没完成的任务数（含本轮失败的）。

    返回
    ----
    ``(keep_going, reason)``。``keep_going`` 为 True 时 ``reason`` 是空串；
    为 False 时 ``reason`` 是一句可以直接打给用户看的话。
    """
    try:
        rounds_done = int(rounds_done)
        max_rounds = int(max_rounds)
        completed_delta = int(completed_delta)
        pending = int(pending)
    except (TypeError, ValueError):
        return False, "续跑判断收到非法数字，先停下"
    if max_rounds < 1:
        max_rounds = 1
    if pending <= 0:
        return False, "没有待处理的任务了"
    if completed_delta <= 0:
        return False, "这一轮没有新完成的任务，先停下免得空转"
    if rounds_done >= max_rounds:
        return False, f"已到轮数上限（{max_rounds} 轮），还剩 {pending} 项"
    return True, ""
