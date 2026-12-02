"""区间补测规则的可运行演示：

    cd backend && python -m scripts.range_demo [额度]

不依赖数据库或外部服务，直接在固定区间场景上运行 ``analyze``，
打印每张短单的决定、候选族、补测项与交接缘由。
"""

import sys

from src.business.algorithm import analyze
from src.business.scenario import range_scenario_rows


def main(quota: int = 4) -> int:
    result = analyze(range_scenario_rows(), 0.52, supplement_quota=quota)
    print(result["summary"])
    print(f"补测额度：{result['quota']['used']}/{result['quota']['capacity']}")
    for row in result["rows"]:
        extra = ""
        if row.get("supplement"):
            extra = f" | 补测项={row['supplement']['field']}({row['supplement']['label']})"
        timeline = ""
        if row["fixture"]:
            timeline = f" | {row['fixture']} {row['start']}-{row['finish']}min setup={row['setup']}"
        print(f"\n{row['sample_id']} [{row['decision']}]{timeline}{extra}")
        print(f"  候选族: {', '.join(row.get('candidate_families') or []) or '-'}")
        print(f"  缘由: {row.get('reason', '')}")
    print("\n交接 deferred：")
    from src.business.handoff import project_handoff

    handoff = project_handoff(result, set())
    for item in handoff["deferred"]:
        print(f"  - {item['sample_id']} {item['cause']}: {item['reason']}")
    return 0


if __name__ == "__main__":
    quota_arg = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    raise SystemExit(main(quota_arg))
