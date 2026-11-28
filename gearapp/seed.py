"""可试装的样例数据（仅当数据库为空且 SEED_SAMPLE 未关闭时写入）。

场景：三级传动，当前总速比 (30/70)·(50/70)·(30/50) = 9/49。
第 2 级主动轮（P-103）锁定。以目标速比 2/7 试装时，
唯一的最少改动方案是把第 1 级换成备件 P-201(40 齿)/P-202(60 齿)，
改动 2 个槽位，P-101/P-102 退为闲置。
"""

SAMPLE_GEARS = [
    # 已装件
    ("P-101", 30),
    ("P-102", 70),
    ("P-103", 50),
    ("P-104", 70),
    ("P-105", 30),
    ("P-106", 50),
    # 备件
    ("P-201", 40),
    ("P-202", 60),
    ("P-203", 20),
    ("P-204", 45),
    ("P-205", 75),
    ("P-206", 35),
]

SAMPLE_STAGES = {1: 100, 2: 120, 3: 80}

# (stage, position, part_no, locked)
SAMPLE_ASSEMBLY = [
    (1, "driver", "P-101", 0),
    (1, "driven", "P-102", 0),
    (2, "driver", "P-103", 1),
    (2, "driven", "P-104", 0),
    (3, "driver", "P-105", 0),
    (3, "driven", "P-106", 0),
]


def seed_sample(db):
    ids = {}
    for part_no, teeth in SAMPLE_GEARS:
        cur = db.execute(
            "INSERT INTO gears (part_no, teeth) VALUES (?, ?)", (part_no, teeth)
        )
        ids[part_no] = cur.lastrowid
    for stage, required in SAMPLE_STAGES.items():
        db.execute(
            "UPDATE stages SET required_sum = ? WHERE stage = ?", (required, stage)
        )
    for stage, position, part_no, locked in SAMPLE_ASSEMBLY:
        db.execute(
            "UPDATE slots SET gear_id = ?, locked = ? WHERE stage = ? AND position = ?",
            (ids[part_no], locked, stage, position),
        )
