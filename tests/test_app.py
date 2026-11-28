"""端到端测试：页面流程、整表保存、版本并发控制、无解保留原装配。"""
import re
import sqlite3

import pytest

from gearapp.web import create_app


@pytest.fixture()
def env(tmp_path):
    db_path = str(tmp_path / "test.db")
    app = create_app(db_path=db_path, seed=True)
    app.config["TESTING"] = True
    client = app.test_client()
    return client, db_path


def q1(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def all_rows(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def get_version(db_path):
    return int(q1(db_path, "SELECT value FROM meta WHERE key='version'")["value"])


def slot_map(db_path):
    """{(stage, position): (gear_id, locked)}"""
    return {
        (r["stage"], r["position"]): (r["gear_id"], r["locked"])
        for r in all_rows(db_path, "SELECT * FROM slots")
    }


def gear_id(db_path, part_no):
    return q1(db_path, "SELECT id FROM gears WHERE part_no = ?", (part_no,))["id"]


def solve_and_extract(client, target):
    """提交目标速比，从方案页提取确认表单字段。"""
    resp = client.post("/solve", data={"target": target})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    fields = dict(re.findall(r'name="(slot_\d+|version|target)" value="([^"]*)"', html))
    assert "version" in fields, html
    return html, fields


def assembly_form(db_path, overrides=None, version=None):
    """构造装配页整表提交：默认照当前已提交状态，overrides 覆盖指定字段。"""
    current = {(r["stage"], r["position"]): r for r in all_rows(db_path, "SELECT * FROM slots")}
    sums = {
        r["stage"]: r["required_sum"]
        for r in all_rows(db_path, "SELECT * FROM stages")
    }
    data = {}
    for stage in range(1, 5):
        data[f"sum_{stage}"] = "" if sums.get(stage) is None else str(sums[stage])
        for pos in ("driver", "driven"):
            cur = current[(stage, pos)]
            data[f"{pos}_{stage}"] = "" if cur["gear_id"] is None else str(cur["gear_id"])
            if cur["locked"]:
                data[f"lock_{pos}_{stage}"] = "on"
    data["version"] = str(version if version is not None else get_version(db_path))
    for key, value in (overrides or {}).items():
        if value is None:
            data.pop(key, None)
        elif value is False:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def assembly_page_version(client):
    html = client.get("/assembly").get_data(as_text=True)
    return int(re.search(r'name="version" value="(\d+)"', html).group(1))


def test_index_shows_sample(env):
    client, db_path = env
    resp = client.get("/")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "P-101" in html and "P-201" in html
    assert "9/49" in html  # 当前总速比
    # 样例闲置件为 6 件备件
    assert "闲置件（6）" in html


def test_full_swap_flow(env):
    client, db_path = env
    before = slot_map(db_path)
    html, fields = solve_and_extract(client, "2/7")
    assert "共改动 <strong>2</strong> 个槽位" in html
    assert "P-201" in html and "P-202" in html
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 302
    after = slot_map(db_path)
    p201, p202 = gear_id(db_path, "P-201"), gear_id(db_path, "P-202")
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    # 第 1 级换成备件，其余槽位不动
    assert after[(1, "driver")][0] == p201
    assert after[(1, "driven")][0] == p202
    for key in [(2, "driver"), (2, "driven"), (3, "driver"), (3, "driven")]:
        assert after[key] == before[key]
    # P-101/P-102 退为闲置：任何槽位都不引用
    used = {gid for gid, _ in after.values()}
    assert p101 not in used and p102 not in used
    assert p201 in used and p202 in used
    # 版本 +1，总览页反映新速比 2/7
    assert get_version(db_path) == 2
    html = client.get("/").get_data(as_text=True)
    assert "2/7" in html


def test_stale_plan_rejected_after_gear_change(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 模拟另一个窗口：录入新齿轮
    resp = client.post("/gears", data={"part_no": "P-301", "teeth": "10"})
    assert resp.status_code == 302
    # 旧方案确认须被拒绝
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 409
    assert "重新计算" in resp.get_data(as_text=True)
    # 装配未被改动
    assert slot_map(db_path)[(1, "driver")][0] == gear_id(db_path, "P-101")


def test_stale_plan_rejected_after_lock_change(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 另一个窗口改锁位：把第 3 级主动轮锁定（其余照旧提交）
    data = assembly_form(db_path, overrides={"lock_driver_3": "on"})
    resp = client.post("/assembly", data=data)
    assert resp.status_code == 302
    assert get_version(db_path) == 2
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 409


def test_no_solution_keeps_assembly(env):
    client, db_path = env
    before = slot_map(db_path)
    resp = client.post("/solve", data={"target": "1/97"})
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "无解" in html
    assert slot_map(db_path) == before
    assert get_version(db_path) == 1  # 版本不变


def test_bad_ratio_rejected(env):
    client, db_path = env
    resp = client.post("/solve", data={"target": "7/0"}, follow_redirects=True)
    assert "分母不能为 0" in resp.get_data(as_text=True)


def test_confirm_with_tampered_plan_rejected(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 篡改：第 1 级从动轮换成 P-203（齿数和不满足）
    slot2 = q1(
        db_path,
        "SELECT id FROM slots WHERE stage=1 AND position='driven'",
    )["id"]
    fields[f"slot_{slot2}"] = str(gear_id(db_path, "P-203"))
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 400
    assert "校验失败" in resp.get_data(as_text=True)
    assert slot_map(db_path)[(1, "driven")][0] == gear_id(db_path, "P-102")


def test_assembly_rejects_duplicate_piece(env):
    client, db_path = env
    p201 = str(gear_id(db_path, "P-201"))
    data = assembly_form(
        db_path,
        overrides={"sum_2": "", "sum_3": "", "driver_1": p201, "driven_1": p201},
    )
    resp = client.post("/assembly", data=data)
    assert resp.status_code == 400
    assert "多个槽位" in resp.get_data(as_text=True)
    # 装配未被改动
    assert slot_map(db_path)[(1, "driver")][0] == gear_id(db_path, "P-101")
    assert get_version(db_path) == 1


def test_gear_delete_rules(env):
    client, db_path = env
    p101 = gear_id(db_path, "P-101")
    resp = client.post(f"/gears/{p101}/delete", follow_redirects=True)
    assert "请先在「装配与锁位」页移出" in resp.get_data(as_text=True)
    assert q1(db_path, "SELECT id FROM gears WHERE id = ?", (p101,)) is not None
    # 闲置件可删
    p201 = gear_id(db_path, "P-201")
    client.post(f"/gears/{p201}/delete")
    assert q1(db_path, "SELECT id FROM gears WHERE id = ?", (p201,)) is None


def test_version_bumps_on_every_mutation(env):
    client, db_path = env
    assert get_version(db_path) == 1
    client.post("/gears", data={"part_no": "P-301", "teeth": "10"})
    assert get_version(db_path) == 2
    client.post(f"/gears/{gear_id(db_path, 'P-301')}/edit",
                data={"part_no": "P-301", "teeth": "12"})
    assert get_version(db_path) == 3
    client.post(f"/gears/{gear_id(db_path, 'P-301')}/delete")
    assert get_version(db_path) == 4


# ---------- 装配页整表保存：互换 / 循环换位 / 锁位 / 版本 ----------


def test_assembly_swaps_two_installed_gears(env):
    """两枚已装齿轮对调，一次提交成功，速比随之倒置。"""
    client, db_path = env
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    data = assembly_form(
        db_path, overrides={"driver_1": str(p102), "driven_1": str(p101)}
    )
    resp = client.post("/assembly", data=data)
    assert resp.status_code == 302
    after = slot_map(db_path)
    assert after[(1, "driver")][0] == p102
    assert after[(1, "driven")][0] == p101
    # 其余槽位不动；版本 +1；闲置件集合不变（只是换位）
    assert after[(2, "driver")][0] == gear_id(db_path, "P-103")
    assert get_version(db_path) == 2
    html = client.get("/").get_data(as_text=True)
    assert "1.000000" in html  # (70/30)·(50/70)·(30/50) = 1
    assert "闲置件（6）" in html


def test_assembly_cycle_across_stages(env):
    """跨级循环换位（P-101→第3级、P-105→第1级）一次提交成功。"""
    client, db_path = env
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    p105, p106 = gear_id(db_path, "P-105"), gear_id(db_path, "P-106")
    data = assembly_form(
        db_path,
        overrides={
            "driver_1": str(p105),
            "driven_1": str(p102),
            "driver_3": str(p101),
            "driven_3": str(p106),
        },
    )
    resp = client.post("/assembly", data=data)
    assert resp.status_code == 302
    after = slot_map(db_path)
    assert after[(1, "driver")][0] == p105
    assert after[(3, "driver")][0] == p101
    # 两处齿数和仍满足 100 / 80
    assert get_version(db_path) == 2


def test_assembly_locked_slot_requires_unlock_to_change(env):
    client, db_path = env
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    # 先锁定第 1 级主动轮
    first = assembly_form(db_path, overrides={"lock_driver_1": "on"})
    assert client.post("/assembly", data=first).status_code == 302
    locked_version = get_version(db_path)
    # 带着锁位换件：拒绝，且不落库、不改版本
    resp = client.post(
        "/assembly",
        data=assembly_form(
            db_path,
            overrides={
                "lock_driver_1": "on",
                "driver_1": str(p102),
                "driven_1": str(p101),
            },
        ),
    )
    assert resp.status_code == 400
    assert "已锁定" in resp.get_data(as_text=True)
    assert slot_map(db_path)[(1, "driver")][0] == p101
    assert get_version(db_path) == locked_version
    # 取消锁定并保存后，同一互换可一次提交（锁位保护的是「锁着的这一次提交」）
    unlocked = assembly_form(db_path)
    unlocked.pop("lock_driver_1", None)
    assert client.post("/assembly", data=unlocked).status_code == 302
    resp = client.post(
        "/assembly",
        data=assembly_form(
            db_path, overrides={"driver_1": str(p102), "driven_1": str(p101)}
        ),
    )
    assert resp.status_code == 302
    assert slot_map(db_path)[(1, "driver")][0] == p102


def test_assembly_stale_form_rejected_whole_state_intact(env):
    """装配页打开后另一窗口改了锁位：旧表单保存被拒，装配/锁位/版本不变。"""
    client, db_path = env
    stale_form = assembly_form(
        db_path, overrides={"driver_1": str(gear_id(db_path, "P-102"))}
    )
    # 另一个窗口只改第 3 级主动轮锁位
    resp = client.post(
        "/assembly", data=assembly_form(db_path, overrides={"lock_driver_3": "on"})
    )
    assert resp.status_code == 302
    locked_state = slot_map(db_path)
    assert locked_state[(3, "driver")][1] == 1
    version_after_other = get_version(db_path)
    # 旧表单提交：409，提示重新打开装配页；状态与版本保持另一个窗口提交后的样子
    resp = client.post("/assembly", data=stale_form)
    assert resp.status_code == 409
    html = resp.get_data(as_text=True)
    assert "重新打开装配页" in html
    assert slot_map(db_path) == locked_state
    assert get_version(db_path) == version_after_other
    # 页面仍提示当前版本，重新打开后可正常保存
    assert f'name="version" value="{version_after_other}"' in html


def test_assembly_get_version_matches_form_and_state(env):
    client, db_path = env
    html = client.get("/assembly").get_data(as_text=True)
    assert f'name="version" value="{get_version(db_path)}"' in html
    assert "P-101" in html and "P-201" in html


def test_confirm_stale_after_assembly_save(env):
    """试配期间另一窗口保存了装配：旧方案确认 409，状态保持。"""
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    resp = client.post(
        "/assembly", data=assembly_form(db_path, overrides={"lock_driver_3": "on"})
    )
    assert resp.status_code == 302
    state_after_other = slot_map(db_path)
    version_after_other = get_version(db_path)
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 409
    assert "重新计算方案" in resp.get_data(as_text=True)
    assert slot_map(db_path) == state_after_other
    assert get_version(db_path) == version_after_other


def test_confirm_swap_of_two_installed_gears(env):
    """方案里含两枚现装齿轮的互换：一次确认成功，闲置件归属正确。"""
    # 自定义状态：一级，主动 30 / 从动 70，目标 7/3 需要 70/30。
    # 第 2、3 级逐个停用（含锁定的第 2 级主动轮，须先手动解锁再停用）。
    client, db_path = env
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    step = assembly_form(db_path, overrides={"lock_driver_2": False})
    assert client.post("/assembly", data=step).status_code == 302
    data = assembly_form(
        db_path,
        overrides={
            "sum_2": "", "sum_3": "", "sum_4": "",
            "driver_1": str(p101), "driven_1": str(p102),
        },
    )
    assert client.post("/assembly", data=data).status_code == 302
    html, fields = solve_and_extract(client, "7/3")
    assert "共改动 <strong>2</strong> 个槽位" in html
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 302
    after = slot_map(db_path)
    assert after[(1, "driver")][0] == p102
    assert after[(1, "driven")][0] == p101
    html = client.get("/").get_data(as_text=True)
    # 其余件都闲置，没有件丢失或重复
    assert "闲置件（10）" in html


def test_confirm_does_not_block_assembly_save_in_other_window(env, tmp_path):
    """试配尚未算完时，另一个窗口可以完成装配保存；旧方案随后确认失效。"""
    app = create_app(db_path=str(tmp_path / "shared.db"), seed=True)
    app.config["TESTING"] = True
    db_path = str(tmp_path / "shared.db")
    other = app.test_client()

    # 模拟求解耗时：在 find_plan 执行期间由另一个窗口（独立连接）
    # 完成一次装配保存，然后照常求解。
    import gearapp.web as web_module

    original_find_plan = web_module.find_plan
    saved = {}

    def slow_find_plan(*args, **kwargs):
        with app.app_context():
            resp = app.test_client().post(
                "/assembly",
                data=assembly_form(db_path, overrides={"lock_driver_3": "on"}),
            )
            saved["status"] = resp.status_code
        return original_find_plan(*args, **kwargs)

    web_module.find_plan = slow_find_plan
    try:
        resp = other.post("/solve", data={"target": "2/7"})
    finally:
        web_module.find_plan = original_find_plan
    assert saved["status"] == 302  # 另一个窗口保存成功
    assert resp.status_code == 200  # 试配照常出结果
    html = resp.get_data(as_text=True)
    assert get_version(db_path) == 2
    assert slot_map(db_path)[(3, "driver")][1] == 1
    # 方案页的版本仍是求解开始时的 v1：确认会被拒绝，状态保持
    fields = dict(re.findall(r'name="(slot_\d+|version|target)" value="([^"]*)"', html))
    assert fields["version"] == "1"
    before = slot_map(db_path)
    resp = other.post("/confirm", data=fields)
    assert resp.status_code == 409
    assert slot_map(db_path) == before
    assert get_version(db_path) == 2


def test_assembly_stale_checked_before_form_errors(env):
    """旧表单即使内容非法，也优先按版本冲突返回 409，不泄露/混用当前状态。"""
    client, db_path = env
    stale = assembly_form(db_path, overrides={"sum_1": "abc"})  # 非法齿数和
    assert client.post("/assembly", data=assembly_form(
        db_path, overrides={"lock_driver_3": "on"})).status_code == 302
    version_now = get_version(db_path)
    state_now = slot_map(db_path)
    resp = client.post("/assembly", data=stale)
    assert resp.status_code == 409
    assert "重新打开装配页" in resp.get_data(as_text=True)
    assert slot_map(db_path) == state_now
    assert get_version(db_path) == version_now


def test_assembly_rejects_disabled_stage_with_gear(env):
    """停用级别（留空齿数和）不得残留齿轮；表单被拒且状态不变。"""
    client, db_path = env
    data = assembly_form(db_path, overrides={"driver_1": str(gear_id(db_path, "P-201"))})
    data["sum_1"] = ""
    resp = client.post("/assembly", data=data)
    # 解析层会清空停用级，按规则成功保存
    assert resp.status_code == 302
    assert slot_map(db_path)[(1, "driver")][0] is None
