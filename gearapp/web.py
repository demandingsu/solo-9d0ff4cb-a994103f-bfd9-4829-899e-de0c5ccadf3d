"""Flask 路由：总览、齿轮库存、装配与锁位、方案计算与确认。"""
import os
import sqlite3
from fractions import Fraction

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .db import (
    MAX_STAGES,
    bump_version,
    close_db,
    get_db,
    get_version,
    init_db,
    read_snapshot,
    write_transaction,
)
from .seed import seed_sample
from .solver import check_assembly, find_plan, parse_ratio, validate_plan

POS_LABEL = {"driver": "主动轮", "driven": "从动轮"}


def create_app(db_path=None, seed=True):
    app = Flask(__name__)
    app.config["DB_PATH"] = db_path or os.environ.get(
        "DB_PATH", os.path.join(os.getcwd(), "gears.db")
    )
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "gearbox-dev-secret")
    seed_env = os.environ.get("SEED_SAMPLE", "1") != "0"
    app.config["SEED_SAMPLE"] = seed and seed_env

    db_dir = os.path.dirname(os.path.abspath(app.config["DB_PATH"]))
    os.makedirs(db_dir, exist_ok=True)

    app.teardown_appcontext(close_db)

    with app.app_context():
        db = get_db()
        init_db(db)
        if app.config["SEED_SAMPLE"]:
            count = db.execute("SELECT COUNT(*) AS c FROM gears").fetchone()["c"]
            if count == 0:
                seed_sample(db)
        db.commit()

    @app.context_processor
    def inject_globals():
        # 页面头部显示的版本号优先使用本次请求装载的状态版本，
        # 保证「齿轮/装配/锁位」与版本号来自同一份已提交状态。
        return {
            "version": g.get("loaded_version") or get_version(get_db()),
            "max_stages": MAX_STAGES,
        }

    @app.template_filter("pos_label")
    def pos_label_filter(pos):
        return POS_LABEL[pos]

    # ---------- 数据装载 ----------

    def load_state(db):
        """一次性读出齿轮、槽位、级别与版本。

        调用方应把本函数放在 read_snapshot 内：版本号与页面展示的
        齿轮/装配/锁位来自同一份已提交状态，供提交时核对。
        """
        gears = [dict(r) for r in db.execute("SELECT * FROM gears ORDER BY part_no")]
        slots = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM slots ORDER BY stage, "
                "CASE position WHEN 'driver' THEN 0 ELSE 1 END"
            )
        ]
        stage_sums = {
            r["stage"]: r["required_sum"]
            for r in db.execute(
                "SELECT * FROM stages WHERE required_sum IS NOT NULL ORDER BY stage"
            )
        }
        state_version = get_version(db)
        g.loaded_version = state_version
        return gears, slots, stage_sums, state_version

    def current_ratio(slots, stage_sums, gears_by_id):
        slot_by = {(s["stage"], s["position"]): s for s in slots}
        ratio = Fraction(1)
        complete = True
        for stage in sorted(stage_sums):
            g_d = slot_by[(stage, "driver")]["gear_id"]
            g_n = slot_by[(stage, "driven")]["gear_id"]
            if g_d is None or g_n is None:
                complete = False
                break
            ratio *= Fraction(gears_by_id[g_d]["teeth"], gears_by_id[g_n]["teeth"])
        return ratio if complete else None

    # ---------- 总览 ----------

    @app.route("/")
    def index():
        db = get_db()
        with read_snapshot(db):
            gears, slots, stage_sums, state_version = load_state(db)
        by_id = {g["id"]: g for g in gears}
        slot_by = {(s["stage"], s["position"]): s for s in slots}
        stage_rows = []
        for stage in range(1, MAX_STAGES + 1):
            row = {"stage": stage, "required": stage_sums.get(stage), "slots": []}
            for pos in ("driver", "driven"):
                s = slot_by[(stage, pos)]
                row["slots"].append(
                    {
                        "position": pos,
                        "label": POS_LABEL[pos],
                        "gear": by_id.get(s["gear_id"]),
                        "locked": bool(s["locked"]),
                    }
                )
            gears_in = [x["gear"] for x in row["slots"] if x["gear"]]
            row["current_sum"] = (
                sum(x["teeth"] for x in gears_in) if len(gears_in) == 2 else None
            )
            stage_rows.append(row)
        used_ids = {s["gear_id"] for s in slots if s["gear_id"] is not None}
        idle = [g for g in gears if g["id"] not in used_ids]
        ratio = current_ratio(slots, stage_sums, by_id)
        return render_template(
            "index.html",
            stage_rows=stage_rows,
            idle=idle,
            ratio=ratio,
            active=bool(stage_sums),
            state_version=state_version,
        )

    # ---------- 齿轮库存 ----------

    def parse_gear_form():
        part_no = request.form.get("part_no", "").strip()
        try:
            teeth = int(request.form.get("teeth", ""))
        except ValueError:
            raise ValueError("齿数须为整数")
        if not part_no:
            raise ValueError("件号不能为空")
        if teeth <= 0:
            raise ValueError("齿数须为正整数")
        return part_no, teeth

    @app.route("/gears", methods=["GET", "POST"])
    def gears():
        db = get_db()
        if request.method == "POST":
            try:
                part_no, teeth = parse_gear_form()
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("gears"))
            try:
                with write_transaction(db):
                    db.execute(
                        "INSERT INTO gears (part_no, teeth) VALUES (?, ?)",
                        (part_no, teeth),
                    )
                    bump_version(db)
            except sqlite3.IntegrityError:
                flash("件号已存在，每件齿轮的件号须唯一", "error")
            else:
                flash(f"已录入 {part_no}（{teeth} 齿）", "ok")
            return redirect(url_for("gears"))
        with read_snapshot(db):
            gears_, slots, _sums, _v = load_state(db)
        slot_of = {s["gear_id"]: s for s in slots if s["gear_id"] is not None}
        rows = []
        for g_ in gears_:
            s = slot_of.get(g_["id"])
            rows.append(
                {
                    **g_,
                    "installed": s is not None,
                    "where": (
                        f"第{s['stage']}级·{POS_LABEL[s['position']]}" if s else "闲置"
                    ),
                }
            )
        return render_template("gears.html", rows=rows)

    @app.route("/gears/<int:gear_id>/edit", methods=["POST"])
    def gear_edit(gear_id):
        db = get_db()
        try:
            part_no, teeth = parse_gear_form()
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("gears"))
        try:
            with write_transaction(db):
                gear = db.execute(
                    "SELECT id FROM gears WHERE id = ?", (gear_id,)
                ).fetchone()
                if gear is None:
                    abort(404)
                db.execute(
                    "UPDATE gears SET part_no = ?, teeth = ? WHERE id = ?",
                    (part_no, teeth, gear_id),
                )
                bump_version(db)
        except sqlite3.IntegrityError:
            flash("件号与其他齿轮重复", "error")
        else:
            flash(f"已更新 {part_no}", "ok")
        return redirect(url_for("gears"))

    @app.route("/gears/<int:gear_id>/delete", methods=["POST"])
    def gear_delete(gear_id):
        db = get_db()
        with write_transaction(db):
            gear = db.execute(
                "SELECT * FROM gears WHERE id = ?", (gear_id,)
            ).fetchone()
            if gear is None:
                abort(404)
            installed = db.execute(
                "SELECT COUNT(*) AS c FROM slots WHERE gear_id = ?", (gear_id,)
            ).fetchone()["c"]
            if installed:
                flash(
                    f"{gear['part_no']} 现装在槽位上，"
                    f"请先在「装配与锁位」页移出后再删除",
                    "error",
                )
                return redirect(url_for("gears"))
            db.execute("DELETE FROM gears WHERE id = ?", (gear_id,))
            bump_version(db)
        flash(f"已删除 {gear['part_no']}", "ok")
        return redirect(url_for("gears"))

    # ---------- 装配与锁位 ----------

    def render_assembly(state=None, form=None):
        """渲染装配页。

        页面上的齿轮列表、槽位、锁位与隐藏的版本号必须来自同一份
        已提交状态（同一个读快照）。form 非空时用它回填用户刚提交的
        内容（提交被拒绝时显示冲突提示，但不落库）。
        """
        db = get_db()
        if state is None:
            with read_snapshot(db):
                state = load_state(db)
        gears_, slots, stage_sums, state_version = state
        slot_by = {(s["stage"], s["position"]): s for s in slots}
        slot_of = {s["gear_id"]: s for s in slots if s["gear_id"] is not None}
        gear_opts = []
        for g_ in gears_:
            s = slot_of.get(g_["id"])
            gear_opts.append(
                {
                    **g_,
                    "where": (
                        f"第{s['stage']}级·{POS_LABEL[s['position']]}" if s else "闲置"
                    ),
                }
            )
        stage_rows = []
        for stage in range(1, MAX_STAGES + 1):
            row = {
                "stage": stage,
                "required": (
                    form["sums"][stage]
                    if form is not None
                    else stage_sums.get(stage)
                ),
                "slots": {},
            }
            for pos in ("driver", "driven"):
                s = slot_by[(stage, pos)]
                if form is not None:
                    row["slots"][pos] = {
                        "gear_id": form["picked"][(stage, pos)],
                        "locked": form["locks"][(stage, pos)],
                    }
                else:
                    row["slots"][pos] = {
                        "gear_id": s["gear_id"],
                        "locked": bool(s["locked"]),
                    }
            stage_rows.append(row)
        return render_template(
            "assembly.html",
            stage_rows=stage_rows,
            gear_opts=gear_opts,
            state_version=state_version,
        )

    def parse_assembly_form():
        """解析装配页整表提交；返回 (sums, picked, locks, errors)。"""
        errors = []
        sums = {}
        picked = {}  # (stage, pos) -> gear_id or None
        locks = {}  # (stage, pos) -> bool
        for stage in range(1, MAX_STAGES + 1):
            raw_sum = request.form.get(f"sum_{stage}", "").strip()
            if raw_sum == "":
                sums[stage] = None
            else:
                try:
                    value = int(raw_sum)
                    if value < 2:
                        raise ValueError
                    sums[stage] = value
                except ValueError:
                    errors.append(
                        f"第{stage}级齿数和须为不小于 2 的整数，或留空停用该级"
                    )
                    sums[stage] = None
            for pos in ("driver", "driven"):
                raw = request.form.get(f"{pos}_{stage}", "").strip()
                gid = None
                if raw:
                    try:
                        gid = int(raw)
                    except ValueError:
                        errors.append(f"第{stage}级{POS_LABEL[pos]}：槽位数据非法")
                        gid = None
                picked[(stage, pos)] = gid
                locks[(stage, pos)] = (
                    request.form.get(f"lock_{pos}_{stage}") == "on"
                )
        # 留空齿数和即停用该级：其槽位一律清空、锁位取消（与页面说明一致）。
        for stage in range(1, MAX_STAGES + 1):
            if sums[stage] is None:
                for pos in ("driver", "driven"):
                    picked[(stage, pos)] = None
                    locks[(stage, pos)] = False
        return sums, picked, locks, errors

    def check_one_piece_per_slot(db):
        """复核「一件一槽」在整表写入后仍然成立。

        写入策略是「先把所有槽位腾空、再一次性写入」：SQLite 的 UNIQUE
        约束逐行检查，逐个 UPDATE 时合法的两件互换/循环换位会瞬时撞上
        UNIQUE(gear_id)，先腾空即可避免。腾空后约束不再替我们兜底，
        所以这里显式复核一次；不合法则抛 IntegrityError 让事务整体回滚。
        """
        dup = db.execute(
            "SELECT gear_id FROM slots WHERE gear_id IS NOT NULL "
            "GROUP BY gear_id HAVING COUNT(*) > 1"
        ).fetchone()
        if dup is not None:
            raise sqlite3.IntegrityError("同一件齿轮被分配到多个槽位")

    @app.route("/assembly", methods=["GET", "POST"])
    def assembly():
        db = get_db()
        if request.method == "POST":
            try:
                submitted_version = int(request.form.get("version", ""))
            except ValueError:
                flash("缺少数据版本，请重新打开装配页后保存", "error")
                return redirect(url_for("assembly"))
            # 解析只读表单，不碰数据库；版本核对在写事务内最先进行，
            # 保证「状态已变」时无论表单是否完整都先返回 409。
            sums, picked, locks, errors = parse_assembly_form()
            # BEGIN IMMEDIATE：版本核对、校验与落库在同一写事务内完成。
            db.execute("BEGIN IMMEDIATE")
            try:
                state = load_state(db)
                gears_, slots, stage_sums, version = state
                if version != submitted_version:
                    # 提交前状态已变：不写任何数据，留在本页提示重开。
                    db.rollback()
                    flash(
                        "装配页打开后，齿轮、装配或锁位已被其他窗口修改，"
                        "本次保存未执行。请重新打开装配页（刷新后重看当前状态）"
                        "再提交。",
                        "error",
                    )
                    return render_assembly(state=state), 409
                if errors:
                    db.rollback()
                    for e in errors:
                        flash(e, "error")
                    return (
                        render_assembly(
                            state=state,
                            form={"sums": sums, "picked": picked, "locks": locks},
                        ),
                        400,
                    )
                error = check_assembly(gears_, slots, sums, picked, locks)
                if error:
                    db.rollback()
                    flash(error, "error")
                    return (
                        render_assembly(
                            state=state,
                            form={"sums": sums, "picked": picked, "locks": locks},
                        ),
                        400,
                    )
                # 退下或换到别处的件先全部腾空，再一次性写入新装配，
                # 使合法的互换/循环换位能一次提交。
                db.execute("UPDATE slots SET gear_id = NULL")
                for stage in range(1, MAX_STAGES + 1):
                    db.execute(
                        "UPDATE stages SET required_sum = ? WHERE stage = ?",
                        (sums[stage], stage),
                    )
                    for pos in ("driver", "driven"):
                        gear_id = picked[(stage, pos)]
                        locked = 1 if locks[(stage, pos)] else 0
                        db.execute(
                            "UPDATE slots SET gear_id = ?, locked = ? "
                            "WHERE stage = ? AND position = ?",
                            (gear_id, locked, stage, pos),
                        )
                check_one_piece_per_slot(db)
                bump_version(db)
                new_version = get_version(db)
                db.commit()
            except sqlite3.IntegrityError:
                if db.in_transaction:
                    db.rollback()
                flash("保存失败：同一件齿轮不能同时装在两个槽位", "error")
                return redirect(url_for("assembly"))
            flash(f"装配与锁位已保存（数据版本 v{new_version}）", "ok")
            return redirect(url_for("assembly"))
        return render_assembly()

    # ---------- 方案计算 ----------

    @app.route("/solve", methods=["GET", "POST"])
    def solve():
        db = get_db()
        # 齿轮、装配、锁位与版本号取自同一份已提交状态。
        with read_snapshot(db):
            gears_, slots, stage_sums, state_version = load_state(db)
        by_id = {g["id"]: g for g in gears_}
        ratio_now = current_ratio(slots, stage_sums, by_id)
        if request.method == "GET":
            return render_template(
                "solve.html",
                no_solution=False,
                target="",
                ratio_now=ratio_now,
                active=bool(stage_sums),
            )
        raw_target = request.form.get("target", "")
        try:
            target = parse_ratio(raw_target)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("solve"))
        if not stage_sums:
            flash("请先在「装配与锁位」页至少启用一级传动并填写齿数和", "error")
            return redirect(url_for("solve"))
        # 求解期间不持有数据库读锁：另一个窗口可以照常保存装配。
        plan = find_plan(gears_, slots, stage_sums, target)
        if plan is None:
            return render_template(
                "solve.html",
                no_solution=True,
                target=raw_target.strip(),
                ratio_now=ratio_now,
                active=True,
            )
        # 组织逐槽展示
        slot_by = {(s["stage"], s["position"]): s for s in slots}
        slot_of = {s["gear_id"]: s for s in slots if s["gear_id"] is not None}
        rows = []
        changes = 0
        ratio_check = Fraction(1)
        stage_checks = []
        for stage in sorted(stage_sums):
            for pos in ("driver", "driven"):
                s = slot_by[(stage, pos)]
                new_gid = plan[s["id"]]
                cur = by_id.get(s["gear_id"]) if s["gear_id"] else None
                new = by_id[new_gid]
                if s["locked"]:
                    status = "锁定照旧"
                elif s["gear_id"] == new_gid:
                    status = "照旧"
                else:
                    status = "改动"
                    changes += 1
                source = ""
                if status == "改动":
                    prev = slot_of.get(new_gid)
                    source = (
                        f"（现装于第{prev['stage']}级·{POS_LABEL[prev['position']]}）"
                        if prev
                        else "（现闲置）"
                    )
                rows.append(
                    {
                        "stage": stage,
                        "pos_label": POS_LABEL[pos],
                        "locked": bool(s["locked"]),
                        "current": cur,
                        "planned": new,
                        "status": status,
                        "source": source,
                    }
                )
            g_d = by_id[plan[slot_by[(stage, "driver")]["id"]]]
            g_n = by_id[plan[slot_by[(stage, "driven")]["id"]]]
            stage_checks.append(
                {
                    "stage": stage,
                    "sum": g_d["teeth"] + g_n["teeth"],
                    "required": stage_sums[stage],
                }
            )
            ratio_check *= Fraction(g_d["teeth"], g_n["teeth"])
        return render_template(
            "plan.html",
            rows=rows,
            changes=changes,
            target=raw_target.strip(),
            ratio_check=ratio_check,
            stage_checks=stage_checks,
            all_slots=slots,
            plan=plan,
            state_version=state_version,
        )

    # ---------- 方案确认 ----------

    @app.route("/confirm", methods=["POST"])
    def confirm():
        db = get_db()
        try:
            submitted_version = int(request.form.get("version", ""))
        except ValueError:
            abort(400, "缺少版本号")
        try:
            target = parse_ratio(request.form.get("target", ""))
        except ValueError as exc:
            abort(400, str(exc))
        # BEGIN IMMEDIATE：版本核对、方案复检与落库是原子的。
        db.execute("BEGIN IMMEDIATE")
        try:
            # 版本号与齿轮/装配/锁位取自同一事务内的同一份状态。
            gears_, slots, stage_sums, version = load_state(db)
            if version != submitted_version:
                db.rollback()
                return render_stale(version)

            planned = {}
            for s in slots:
                key = f"slot_{s['id']}"
                if key not in request.form:
                    db.rollback()
                    return render_stale(version, reason="方案数据不完整")
                raw = request.form[key].strip()
                try:
                    planned[s["id"]] = int(raw) if raw else None
                except ValueError:
                    db.rollback()
                    return render_stale(version, reason="方案数据非法")
            error = validate_plan(gears_, slots, stage_sums, planned, target)
            if error:
                db.rollback()
                return (
                    render_template(
                        "message.html", title="方案校验失败", message=error
                    ),
                    400,
                )
            # 锁位在确认换装时保持不变（方案已保证锁定槽位照旧）。
            db.execute("UPDATE slots SET gear_id = NULL")
            for s in slots:
                db.execute(
                    "UPDATE slots SET gear_id = ? WHERE id = ?",
                    (planned[s["id"]], s["id"]),
                )
            check_one_piece_per_slot(db)
            bump_version(db)
            new_version = get_version(db)
            db.commit()
        except sqlite3.IntegrityError:
            if db.in_transaction:
                db.rollback()
            return (
                render_template(
                    "message.html",
                    title="方案校验失败",
                    message="同一件齿轮被分配到多个槽位，请重新计算",
                ),
                400,
            )
        flash(f"换装完成，装配与闲置件已更新（数据版本 v{new_version}）", "ok")
        return redirect(url_for("index"))

    def render_stale(version, reason=None):
        """方案失效：旧方案不能确认，装配/锁位/闲置件/版本均保持原样。"""
        return (
            render_template("stale.html", version=version, reason=reason),
            409,
        )

    return app
