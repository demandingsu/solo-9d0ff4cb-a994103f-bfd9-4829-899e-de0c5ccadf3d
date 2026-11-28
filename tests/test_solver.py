"""求解器单元测试：齿数和约束、精确速比、最少改动、锁位、一件一槽。"""
from fractions import Fraction

import pytest

from gearapp.solver import check_assembly, find_plan, parse_ratio, validate_plan


def make_state():
    """样例状态：三级传动，P-103 锁定在第 2 级主动轮。"""
    gears = [
        {"id": 1, "part_no": "P-101", "teeth": 30},
        {"id": 2, "part_no": "P-102", "teeth": 70},
        {"id": 3, "part_no": "P-103", "teeth": 50},
        {"id": 4, "part_no": "P-104", "teeth": 70},
        {"id": 5, "part_no": "P-105", "teeth": 30},
        {"id": 6, "part_no": "P-106", "teeth": 50},
        {"id": 7, "part_no": "P-201", "teeth": 40},
        {"id": 8, "part_no": "P-202", "teeth": 60},
        {"id": 9, "part_no": "P-203", "teeth": 20},
        {"id": 10, "part_no": "P-204", "teeth": 45},
        {"id": 11, "part_no": "P-205", "teeth": 75},
        {"id": 12, "part_no": "P-206", "teeth": 35},
    ]
    # 槽位 id：1..8，按 (级, 主动/从动) 排列
    current = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: None, 8: None}
    locked = {3: True}
    slots = []
    sid = 0
    for stage in (1, 2, 3, 4):
        for pos in ("driver", "driven"):
            sid += 1
            slots.append(
                {
                    "id": sid,
                    "stage": stage,
                    "position": pos,
                    "gear_id": current[sid],
                    "locked": 1 if locked.get(sid) else 0,
                }
            )
    stage_sums = {1: 100, 2: 120, 3: 80}
    return gears, slots, stage_sums


def count_changes(slots, plan):
    return sum(1 for s in slots if s["gear_id"] != plan[s["id"]])


def test_min_change_plan_for_sample():
    gears, slots, sums = make_state()
    plan = find_plan(gears, slots, sums, Fraction(2, 7))
    assert plan is not None
    # 唯一的最少改动方案：第 1 级换成 P-201/P-202，其余照旧
    assert plan[1] == 7 and plan[2] == 8
    assert plan[3] == 3 and plan[4] == 4
    assert plan[5] == 5 and plan[6] == 6
    assert plan[7] is None and plan[8] is None
    assert count_changes(slots, plan) == 2
    # 方案须通过完整校验
    assert validate_plan(gears, slots, sums, plan, Fraction(2, 7)) is None


def test_current_ratio_is_not_target():
    gears, slots, sums = make_state()
    # 当前速比 9/49 本身可行且改动为 0
    plan = find_plan(gears, slots, sums, Fraction(9, 49))
    assert plan is not None
    assert count_changes(slots, plan) == 0


def test_no_solution_returns_none():
    gears, slots, sums = make_state()
    assert find_plan(gears, slots, sums, Fraction(1, 97)) is None


def test_locked_slot_blocks_only_swap():
    gears, slots, sums = make_state()
    # 锁死第 1 级主动轮后，2/7 无解（手工枚举验证过）
    slots[0]["locked"] = 1
    assert find_plan(gears, slots, sums, Fraction(2, 7)) is None


def test_locked_slot_kept_in_plan():
    gears, slots, sums = make_state()
    plan = find_plan(gears, slots, sums, Fraction(2, 7))
    assert plan[3] == 3  # P-103 仍在第 2 级主动轮


def test_same_piece_cannot_fill_two_slots():
    # 只有一件 4 齿和一件 6 齿，两级都要求齿数和 10：
    # 若允许一件多槽则 (4/6)^2 可达，实际必须判无解
    gears = [
        {"id": 1, "part_no": "A", "teeth": 4},
        {"id": 2, "part_no": "B", "teeth": 6},
    ]
    slots = [
        {"id": i, "stage": st, "position": pos, "gear_id": None, "locked": 0}
        for i, (st, pos) in enumerate(
            [(1, "driver"), (1, "driven"), (2, "driver"), (2, "driven")], start=1
        )
    ]
    sums = {1: 10, 2: 10}
    assert find_plan(gears, slots, sums, Fraction(4, 9)) is None
    # 单级则可行
    plan = find_plan(gears, slots, {1: 10}, Fraction(2, 3))
    assert plan is not None
    assert {plan[1], plan[2]} == {1, 2}


def test_locked_empty_slot_makes_stage_infeasible():
    gears, slots, sums = make_state()
    slots[0]["gear_id"] = None
    slots[0]["locked"] = 1  # 锁定空槽：该级无法补齐
    assert find_plan(gears, slots, sums, Fraction(2, 7)) is None


def test_four_stage_supported():
    # 四级：每级一对 (20,30)，目标 (2/3)^4 = 16/81
    gears = [
        {"id": i, "part_no": f"G{i}", "teeth": t}
        for i, t in enumerate([20, 30] * 4, start=1)
    ]
    slots = []
    sid = 0
    for st in (1, 2, 3, 4):
        for pos in ("driver", "driven"):
            sid += 1
            slots.append(
                {"id": sid, "stage": st, "position": pos, "gear_id": None, "locked": 0}
            )
    sums = {1: 50, 2: 50, 3: 50, 4: 50}
    plan = find_plan(gears, slots, sums, Fraction(16, 81))
    assert plan is not None
    assert validate_plan(gears, slots, sums, plan, Fraction(16, 81)) is None


def test_parse_ratio():
    assert parse_ratio("2/7") == Fraction(2, 7)
    assert parse_ratio(" 3 / 5 ") == Fraction(3, 5)
    assert parse_ratio("4") == Fraction(4, 1)
    assert parse_ratio("6/4") == Fraction(3, 2)
    for bad in ("", "7/0", "0/5", "-1/2", "abc", "1/2/3", None):
        with pytest.raises(ValueError):
            parse_ratio(bad)


def test_validate_plan_rejects_tampering():
    gears, slots, sums = make_state()
    plan = find_plan(gears, slots, sums, Fraction(2, 7))
    # 篡改：把第 1 级从动轮换成别的件，齿数和不再满足
    bad = dict(plan)
    bad[2] = 9  # P-203 20 齿，40+20 ≠ 100
    assert validate_plan(gears, slots, sums, bad, Fraction(2, 7)) is not None
    # 篡改：目标速比不符
    assert validate_plan(gears, slots, sums, plan, Fraction(1, 3)) is not None
    # 篡改：一件占两槽
    bad2 = dict(plan)
    bad2[4] = bad2[3]
    assert validate_plan(gears, slots, sums, bad2, Fraction(2, 7)) is not None


def plan_by_pos(slots, plan):
    """validate_plan / check_assembly 需要的 {(stage, position): gear_id}。"""
    return {(s["stage"], s["position"]): plan[s["id"]] for s in slots}


def all_unlocked():
    return {(stage, pos): False for stage in (1, 2, 3, 4) for pos in ("driver", "driven")}


def test_check_assembly_allows_swap_of_two_live_gears():
    gears, slots, sums = make_state()
    byteam = plan_by_pos(slots, find_plan(gears, slots, sums, Fraction(9, 49)))
    assert check_assembly(gears, slots, sums, byteam, all_unlocked()) is None
    # 第 1 级两枚已装件互换（无锁）合法
    swapped = dict(byteam)
    swapped[(1, "driver")] = 2
    swapped[(1, "driven")] = 1
    assert check_assembly(gears, slots, sums, swapped, all_unlocked()) is None


def test_check_assembly_still_rejects_duplicate_and_unknown():
    gears, slots, sums = make_state()
    current = {(s["stage"], s["position"]): s["gear_id"] for s in slots}
    dup = dict(current)
    dup[(1, "driver")] = dup[(1, "driven")] = 7
    assert "多个槽位" in check_assembly(gears, slots, sums, dup, all_unlocked())
    unknown = dict(current)
    unknown[(1, "driver")] = 999
    assert "不存在" in check_assembly(gears, slots, sums, unknown, all_unlocked())
    # 停用级别不得有件
    disabled = dict(current)
    assert "停用" in check_assembly(
        gears, slots, {1: 100, 2: 120}, disabled, all_unlocked()
    )


def test_check_assembly_lock_rules():
    gears, slots, sums = make_state()
    current = {(s["stage"], s["position"]): s["gear_id"] for s in slots}
    # 第 2 级主动轮 P-103 已锁定：换件被拒、保留合法
    swap_locked = dict(current)
    swap_locked[(2, "driver")] = 11
    assert "已锁定" in check_assembly(
        gears, slots, sums, swap_locked, all_unlocked()
    )
    assert check_assembly(gears, slots, sums, dict(current), all_unlocked()) is None
    # 锁定槽位不得清空
    cleared = dict(current)
    cleared[(2, "driver")] = None
    assert "已锁定" in check_assembly(gears, slots, sums, cleared, all_unlocked())
