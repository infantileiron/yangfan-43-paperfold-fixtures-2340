from .clustering import cluster
from .profiles import prepare
from .scheduling import plan_shift


def analyze(rows, parameter, supplement_quota=None, quota=None):
    ordered, features = prepare(rows)
    representatives, iterations = cluster(features, parameter)
    output, remaining, quota_ledger, supplement_plans = plan_shift(
        ordered, features, representatives, parameter=parameter,
        quota=quota, supplement_quota=supplement_quota,
    )
    scheduled = sum(row["fixture"] is not None for row in output)
    waiting = sum(row["decision"] == "待补测" for row in output)
    independent = sum(row["decision"] == "独立试压" for row in output)
    return dict(
        rows=output,
        remaining=remaining,
        quota=quota_ledger.snapshot(),
        supplements=supplement_plans,
        summary=f"{scheduled} / {len(output)} 张短单进入本班压机。",
        metrics=[
            dict(label="轮廓分族数", value=len(set(representatives))),
            dict(label="消息迭代次数", value=int(iterations)),
            dict(label="本班压次", value=sum(row["presses"] for row in output if row["fixture"])),
            dict(label="压机占用分钟", value=max((row["finish"] for row in output if row["fixture"]), default=0)),
            dict(label="待补测单", value=int(waiting)),
            dict(label="独立试压单", value=int(independent)),
            dict(label="补测额度领用", value=f"{quota_ledger.used}/{quota_ledger.capacity}"),
        ],
        notes=[
            "以历史试条、在库夹具和该班订单共同分族。",
            "班外另行压测，独立试压单保留原始排程原因。",
            "范围截面按整个区间判定：按最近族代表找全候选族，仅当始终同族且同一夹具在全范围逐列合用才排产。",
            "跨族单最多补测一项，选择最坏情况下排除候选族最多的截面；补测共用当班额度，并发领用不超额、重试不重复扣。",
            "待补测单不挡已确定的单；实测回传收窄范围后重新判定，未领到额度或仍不合用者转独立试压，并在交接接口写明缘由。",
        ],
    )
