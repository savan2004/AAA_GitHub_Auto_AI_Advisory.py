"""Release-gate coverage accounting for central roster datasets."""


def summarize(roster, *, daily=(), technical=(), fundamentals=(), corporate_actions=(), intraday=()):
    roster = tuple(dict.fromkeys(roster))
    target = len(roster)
    def one(values):
        present = set(values) & set(roster)
        return {"matched": len(present), "target": target, "missing": sorted(set(roster) - present),
                "complete": len(present) == target}
    out = {"target": target, "daily": one(daily), "technical": one(technical),
           "fundamentals": one(fundamentals), "corporate_actions": one(corporate_actions),
           "intraday": one(intraday)}
    out["release_ready"] = target == 700 and all(out[k]["complete"] for k in out if k not in ("target", "release_ready"))
    return out
