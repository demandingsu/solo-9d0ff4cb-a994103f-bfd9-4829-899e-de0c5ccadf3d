"""定轴轮系换装求解器。

约束（与需求逐条对应）：
- 每级主动轮 + 从动轮齿数之和 == 该级要求的齿数和（轴位固定，中心距不变）；
- 各级「主动轮齿数 / 从动轮齿数」之积 == 目标速比（分数精确比较，无浮点误差）；
- 锁定槽位保持原件不动（锁定空槽没有可补的件，该级判为无解）；
- 同一件齿轮（按件号/ID）最多占一个槽位；
- 目标：可行方案中改动槽位数最少。

求解方法：对每级枚举满足齿数和与锁位约束的有序齿轮对，
再按级做深度优先搜索（分支限界），以改动槽位数最小化为目标。
候选按改动数升序排列，找到的首个最优解即确定解，结果可复现。
"""
from fractions import Fraction

POSITIONS = ("driver", "driven")
POS_LABEL = {"driver": "主动轮", "driven": "从动轮"}
MAX_STAGES = 4


def parse_ratio(text):
    """把 '2/7'（或整数 '3'）解析为正的 Fraction，非法输入抛 ValueError。"""
    if text is None:
        raise ValueError("目标速比不能为空")
    text = text.strip()
    if not text:
        raise ValueError("目标速比不能为空")
    if "/" in text:
        parts = text.split("/")
        if len(parts) != 2:
            raise ValueError(f"速比格式应为 分子/分母，收到：{text!r}")
        num_s, den_s = parts[0].strip(), parts[1].strip()
    else:
        num_s, den_s = text, "1"
    try:
        num, den = int(num_s), int(den_s)
    except ValueError:
        raise ValueError(f"速比的分子分母须为整数，收到：{text!r}") from None
    if den == 0:
        raise ValueError("速比分母不能为 0")
    ratio = Fraction(num, den)
    if ratio <= 0:
        raise ValueError("速比须为正数")
    return ratio


def find_plan(gears, slots, stage_sums, target):
    """求改动槽位最少的装配方案。

    参数：
        gears:      [{'id', 'part_no', 'teeth'}, ...] 全部齿轮（已装 + 备件）
        slots:      [{'id', 'stage', 'position', 'gear_id', 'locked'}, ...] 全部槽位
        stage_sums: {stage: required_sum} 仅包含启用的级别
        target:     Fraction 目标速比

    返回：{slot_id: gear_id or None} 覆盖所有槽位（未启用级别为 None）；
          无解返回 None。
    """
    if not isinstance(target, Fraction) or target <= 0:
        raise ValueError("target 须为正的 Fraction")

    by_id = {g["id"]: g for g in gears}
    slot_by = {(s["stage"], s["position"]): s for s in slots}
    stages = sorted(stage_sums)

    # 每级的候选齿轮对：(改动数, 主动轮 id, 从动轮 id)
    stage_candidates = []
    for stage in stages:
        required = stage_sums[stage]
        slot_d = slot_by[(stage, "driver")]
        slot_n = slot_by[(stage, "driven")]
        candidates = []
        for g_d in gears:
            for g_n in gears:
                if g_d["id"] == g_n["id"]:
                    continue
                if g_d["teeth"] + g_n["teeth"] != required:
                    continue
                # 锁定槽位保持原件：锁定空槽无法补件，该级无可行配对。
                if slot_d["locked"] and slot_d["gear_id"] != g_d["id"]:
                    continue
                if slot_n["locked"] and slot_n["gear_id"] != g_n["id"]:
                    continue
                changes = (g_d["id"] != slot_d["gear_id"]) + (
                    g_n["id"] != slot_n["gear_id"]
                )
                candidates.append((changes, g_d["id"], g_n["id"]))
        candidates.sort()
        if not candidates:
            return None  # 某一级无可行配对（含锁定空槽等情况），整体无解
        stage_candidates.append((slot_d["id"], slot_n["id"], candidates))

    best_changes = [None]
    best_assign = [None]
    assign = {}

    def dfs(idx, used, changes, ratio):
        if best_changes[0] is not None and changes >= best_changes[0]:
            return
        if idx == len(stage_candidates):
            if ratio == target:
                best_changes[0] = changes
                best_assign[0] = dict(assign)
            return
        slot_d_id, slot_n_id, candidates = stage_candidates[idx]
        g_d_teeth = by_id  # 局部别名
        for ch, g_d, g_n in candidates:
            if g_d in used or g_n in used:
                continue
            new_changes = changes + ch
            if best_changes[0] is not None and new_changes >= best_changes[0]:
                continue
            assign[slot_d_id] = g_d
            assign[slot_n_id] = g_n
            used.add(g_d)
            used.add(g_n)
            dfs(
                idx + 1,
                used,
                new_changes,
                ratio * Fraction(g_d_teeth[g_d]["teeth"], g_d_teeth[g_n]["teeth"]),
            )
            used.discard(g_d)
            used.discard(g_n)
            del assign[slot_d_id]
            del assign[slot_n_id]

    dfs(0, set(), 0, Fraction(1))
    if best_assign[0] is None:
        return None
    plan = {s["id"]: None for s in slots}
    plan.update(best_assign[0])
    return plan


def check_assembly(gears, slots, stage_sums, planned, locks):
    """校验一份「装配页整表提交」的装配。

    与 validate_plan 的区别：这里校验的是装配本身（装配页保存），
    不要求总速比等于某个目标。仍沿用一件一槽与锁位规则：
    一件齿轮只能占一个槽位；已提交状态中锁定的槽位，其齿轮不得改变
    （锁定空槽也不得补装）。如需换锁定位上的件，先取消锁定并保存，
    下一次提交再换件。

    参数：
        planned: {(stage, position): gear_id or None}，须覆盖全部槽位。
        locks:   {(stage, position): bool} 本次提交后的锁位（仅用于完整性检查）。

    返回错误信息或 None；不做任何数据库操作，也不修改传入数据。
    """
    gear_ids = {g["id"] for g in gears}
    slot_by = {(s["stage"], s["position"]): s for s in slots}
    seen = {}
    for stage in range(1, MAX_STAGES + 1):
        for pos in POSITIONS:
            key = (stage, pos)
            if key not in planned or key not in locks:
                return f"第{stage}级{POS_LABEL[pos]}缺少槽位数据"
            gid = planned[key]
            slot = slot_by[key]
            if stage not in stage_sums:
                # 停用级别：槽位必须清空（页面说明：留空停用即清空该级）。
                if gid is not None:
                    return f"第{stage}级已停用，其槽位不得装配齿轮"
                if slot["locked"] and slot["gear_id"] is not None:
                    return (
                        f"第{stage}级{POS_LABEL[pos]}槽位已锁定，"
                        f"不得随停用清空；如需停用该级请先取消锁定并保存"
                    )
                continue
            if gid is None:
                if slot["locked"] and slot["gear_id"] is not None:
                    return (
                        f"第{stage}级{POS_LABEL[pos]}槽位已锁定，"
                        f"不得清空；如需清空请先取消锁定并保存"
                    )
                continue  # 未锁定槽位允许留空
            if gid not in gear_ids:
                return f"第{stage}级{POS_LABEL[pos]}：所选齿轮不存在"
            if gid in seen:
                return (
                    f"同一件齿轮被分配到多个槽位"
                    f"（第{seen[gid][0]}级{seen[gid][1]}与第{stage}级{POS_LABEL[pos]}）"
                )
            seen[gid] = (stage, POS_LABEL[pos])
            if slot["locked"] and gid != slot["gear_id"]:
                return (
                    f"第{stage}级{POS_LABEL[pos]}槽位已锁定，"
                    f"如需换件请先取消该槽位的锁定并保存"
                )
    return None


def validate_plan(gears, slots, stage_sums, planned, target):
    """确认前对待执行的方案做完整校验，返回错误信息或 None。

    planned: {slot_id: gear_id or None}，须覆盖所有槽位。
    """
    by_id = {g["id"]: g for g in gears}
    for s in slots:
        if s["id"] not in planned:
            return "方案缺少槽位数据，请重新计算"
    for gid in planned.values():
        if gid is not None and gid not in by_id:
            return "方案包含不存在的齿轮，请重新计算"
    used = [gid for gid in planned.values() if gid is not None]
    if len(used) != len(set(used)):
        return "同一件齿轮被分配到多个槽位"

    slot_by = {(s["stage"], s["position"]): s for s in slots}
    ratio = Fraction(1)
    for stage in sorted(stage_sums):
        required = stage_sums[stage]
        slot_d = slot_by[(stage, "driver")]
        slot_n = slot_by[(stage, "driven")]
        g_d = planned[slot_d["id"]]
        g_n = planned[slot_n["id"]]
        if g_d is None or g_n is None:
            return f"第{stage}级槽位未排满"
        if slot_d["locked"] and slot_d["gear_id"] != g_d:
            return f"第{stage}级主动轮槽位已锁定，不得变更"
        if slot_n["locked"] and slot_n["gear_id"] != g_n:
            return f"第{stage}级从动轮槽位已锁定，不得变更"
        if by_id[g_d]["teeth"] + by_id[g_n]["teeth"] != required:
            return f"第{stage}级两轮齿数之和不等于要求的 {required}"
        ratio *= Fraction(by_id[g_d]["teeth"], by_id[g_n]["teeth"])
    for s in slots:
        if s["stage"] not in stage_sums and planned[s["id"]] is not None:
            return "未启用的级别不得装配齿轮"
    if ratio != target:
        return f"总速比 {ratio} 不等于目标 {target}"
    return None
