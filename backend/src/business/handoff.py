def project_handoff(result, approved):
    stations = {key: dict(remaining=value, planned=[], authorized=[])
                for key, value in result["remaining"].items()}
    deferred = []
    machine_timeline = []
    for row in result["rows"]:
        identifier = row["sample_id"]
        signed = identifier in approved
        fixture = row["fixture"]
        if fixture is None:
            deferred.append(dict(
                sample_id=identifier,
                due=row["due"],
                cause=row["decision"],
                reason=row.get("reason") or row["decision"],
                reason_code=row.get("reason_code"),
                family=row.get("family"),
                candidate_families=row.get("candidate_families") or [],
                supplement=row.get("supplement"),
                approved=signed,
            ))
            continue
        station = stations[fixture]
        station["planned"].append(identifier)
        if signed:
            station["authorized"].append(identifier)
        machine_timeline.append(dict(sample_id=identifier, fixture=fixture, start=row["start"],
                                     finish=row["finish"], setup=row["setup"], authorized=signed,
                                     reason=row.get("reason", "")))
    return dict(
        rows=result["rows"],
        stations=stations,
        deferred=deferred,
        machine_timeline=machine_timeline,
        quota=result.get("quota"),
        supplements=result.get("supplements", []),
    )
