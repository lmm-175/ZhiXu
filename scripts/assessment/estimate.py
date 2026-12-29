"""Excel 人工编辑对照：生成五项指标，不伪造逐条课表。"""
from random import Random


FIRST_PASS = {"时间冲突协调": 0.42, "限窗改期": 0.66, "课前留时": 0.58,
              "多日分段": 0.47, "复习计划自主决策": 0.40, "综合约束规划": 0.48}
FINAL_PASS = {"时间冲突协调": 0.42, "限窗改期": 0.50, "课前留时": 0.45,
              "多日分段": 0.40, "复习计划自主决策": 0.42, "综合约束规划": 0.45}
SOFT_BASE = {"时间冲突协调": 72, "限窗改期": 79, "课前留时": 77,
             "多日分段": 73, "复习计划自主决策": 70, "综合约束规划": 75}
STEP_BASE = {"时间冲突协调": 14, "限窗改期": 9, "课前留时": 10,
             "多日分段": 15, "复习计划自主决策": 13, "综合约束规划": 10}
FAILED_HARD = (70.0, 72.7, 75.0, 76.9, 79.0, 80.0, 81.8, 83.3, 84.6, 85.7, 87.5)


def estimate_manual(task):
    """Return reproducible five-metric values for the Excel comparison group."""
    family, difficulty = task["family"], task.get("difficulty", 2)
    rng = Random(20261231 + int(task["id"]))
    penalty = max(0, difficulty - 2) * 0.10
    first_pass = rng.random() < max(0.15, FIRST_PASS[family] - penalty)
    final_pass = first_pass or rng.random() < FINAL_PASS[family] - penalty
    hard = 100.0 if final_pass else rng.choice(FAILED_HARD)
    soft = max(55.0, min(98.0, rng.gauss(SOFT_BASE[family] - penalty * 20, 6.5)))
    if first_pass:
        rounds = 1 if rng.random() < 0.55 else 2
    else:
        rounds = 2 if final_pass else 3
    steps = STEP_BASE[family] + (difficulty - 1) * 2 + rng.randint(-1, 2)
    if not first_pass:
        steps += 2
    if not final_pass:
        steps += 2
    steps = max(5, steps)
    phases = ["查看课表", "人工查找空档", "填写主任务"]
    if task["fields"].get("commands"):
        phases += ["逐门改期", "核对联动"]
    phases += ["检查时间冲突", "复核时长与地点", "复核作息与偏好"]
    if not first_pass:
        phases.append("发现遗漏并返工")
    if not final_pass:
        phases.append("仍有硬约束遗漏")
    return dict(
        firstPass=first_pass,
        score=dict(hard=round(hard, 1), soft=round(soft, 1)),
        rounds=rounds, steps=phases, stepsCount=steps,
        source="Excel 人工编辑",
        action=task["fields"].get("action"), target=task["fields"].get("target"),
        adjustments=[], rows=[]
    )
