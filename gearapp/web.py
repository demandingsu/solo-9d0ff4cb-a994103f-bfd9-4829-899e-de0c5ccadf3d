"""Flask 路由：总览、齿轮库存、装配与锁位、方案计算与确认。"""
import os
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

from .db import MAX_STAGES, bump_version, close_db, get_db, get_version, init_db
from .seed import seed_sample
from .solver import find_plan, parse_ratio, validate_plan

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
        return {"version": get_version(get_db()), "max_stages": MAX_STAGES}

    # ---------- 数据装载 ----------

    def load_state(db):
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
        return gears, slots, stage_sums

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
        gears, slots, stage_sums = load_state(db)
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
                db.execute(
                    "INSERT INTO gears (part_no, teeth) VALUES (?, ?)",
                    (part_no, teeth),
                )
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
            except Exception:
                db.rollback()
                flash("件号已存在，每件齿轮的件号须唯一", "error")
            else:
                bump_version(db)
                db.commit()
                flash(f"已录入 {part_no}（{teeth} 齿）", "ok")
            return redirect(url_for("gears"))
        gears_, slots, _ = load_state(db)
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
        gear = db.execute("SELECT * FROM gears WHERE id = ?", (gear_id,)).fetchone()
        if gear is None:
            abort(404)
        try:
            part_no, teeth = parse_gear_form()
            db.execute(
                "UPDATE gears SET part_no = ?, teeth = ? WHERE id = ?",
                (part_no, teeth, gear_id),
            )
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        except Exception:
            db.rollback()
            flash("件号与其他齿轮重复", "error")
        else:
            bump_version(db)
            db.commit()
            flash(f"已更新 {part_no}", "ok")
        return redirect(url_for("gears"))

    @app.route("/gears/<int:gear_id>/delete", methods=["POST"])
    def gear_delete(gear_id):
        db = get_db()
        gear = db.execute("SELECT * FROM gears WHERE id = ?", (gear_id,)).fetchone()
        if gear is None:
            abort(404)
        installed = db.execute(
            "SELECT COUNT(*) AS c FROM slots WHERE gear_id = ?", (gear_id,)
        ).fetchone()["c"]
        if installed:
            flash(
                f"{gear['part_no']} 现装在槽位上，请先在「装配与锁位」页移出后再删除",
                "error",
            )
            return redirect(url_for("gears"))
        db.execute("DELETE FROM gears WHERE id = ?", (gear_id,))
        bump_version(db)
        db.commit()
        flash(f"已删除 {gear['part_no']}", "ok")
        return redirect(url_for("gears"))

    # ---------- 装配与锁位 ----------

    @app.route("/assembly", methods=["GET", "POST"])
    def assembly():
        db = get_db()
        if request.method == "POST":
            gears_, slots, _ = load_state(db)
            gear_ids = {g["id"] for g in gears_}
            errors = []
            sums = {}
            picked = {}  # (stage, pos) -> gear_id or None
            seen = {}  # gear_id -> stage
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
                        errors.append(f"第{stage}级齿数和须为不小于 2 的整数，或留空停用该级")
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
                        else:
                            if gid not in gear_ids:
                                errors.append(
                                    f"第{stage}级{POS_LABEL[pos]}：所选齿轮不存在"
                                )
                                gid = None
                            elif gid in seen:
                                errors.append(
                                    f"同一件齿轮被分配到多个槽位"
                                    f"（第{seen[gid]}级与第{stage}级）"
                                )
                            else:
                                seen[gid] = stage
                    picked[(stage, pos)] = gid if sums[stage] is not None else None
            if errors:
                for e in errors:
                    flash(e, "error")
                return redirect(url_for("assembly"))
            for stage in range(1, MAX_STAGES + 1):
                db.execute(
                    "UPDATE stages SET required_sum = ? WHERE stage = ?",
                    (sums[stage], stage),
                )
                for pos in ("driver", "driven"):
                    locked = (
                        1
                        if sums[stage] is not None
                        and request.form.get(f"lock_{pos}_{stage}") == "on"
                        else 0
                    )
                    db.execute(
                        "UPDATE slots SET gear_id = ?, locked = ? "
                        "WHERE stage = ? AND position = ?",
                        (picked[(stage, pos)], locked, stage, pos),
                    )
            bump_version(db)
            db.commit()
            flash(f"装配与锁位已保存（数据版本 v{get_version(db)}）", "ok")
            return redirect(url_for("assembly"))
        gears_, slots, stage_sums = load_state(db)
        by_id = {g["id"]: g for g in gears_}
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
            row = {"stage": stage, "required": stage_sums.get(stage), "slots": {}}
            for pos in ("driver", "driven"):
                s = slot_by[(stage, pos)]
                row["slots"][pos] = {
                    "gear_id": s["gear_id"],
                    "locked": bool(s["locked"]),
                }
            stage_rows.append(row)
        return render_template(
            "assembly.html", stage_rows=stage_rows, gear_opts=gear_opts
        )

    # ---------- 方案计算 ----------

    @app.route("/solve", methods=["GET", "POST"])
    def solve():
        db = get_db()
        gears_, slots, stage_sums = load_state(db)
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
        # BEGIN IMMEDIATE：确认期间独占写锁，版本检查与落库是原子的
        db.execute("BEGIN IMMEDIATE")
        version = get_version(db)
        if version != submitted_version:
            db.rollback()
            return render_template("stale.html", version=version), 409
        gears_, slots, stage_sums = load_state(db)
        planned = {}
        for s in slots:
            key = f"slot_{s['id']}"
            if key not in request.form:
                db.rollback()
                abort(400, "方案数据不完整，请重新计算")
            raw = request.form[key].strip()
            try:
                planned[s["id"]] = int(raw) if raw else None
            except ValueError:
                db.rollback()
                abort(400, "方案数据非法，请重新计算")
        error = validate_plan(gears_, slots, stage_sums, planned, target)
        if error:
            db.rollback()
            return (
                render_template("message.html", title="方案校验失败", message=error),
                400,
            )
        for s in slots:
            db.execute(
                "UPDATE slots SET gear_id = ? WHERE id = ?",
                (planned[s["id"]], s["id"]),
            )
        bump_version(db)
        db.commit()
        flash(f"换装完成，装配与闲置件已更新（数据版本 v{get_version(db)}）", "ok")
        return redirect(url_for("index"))

    return app
