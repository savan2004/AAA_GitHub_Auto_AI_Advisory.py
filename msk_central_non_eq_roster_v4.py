from hashlib import sha256

NON_EQ_SERIES = frozenset(('BE','BZ','RR','IV'))


def select_non_eq_roster(symbols, *, get, parse, urls):
    """Keep the best single observed roster; never union mirror identities."""
    wanted = set(symbols)
    best = ({}, {}, None, None)
    diagnostics = []
    for url in urls:
        try:
            raw = get(url, 2_000_000)
            members, kinds, _ = parse(raw)
            accepted = {s: members[s] for s in symbols if s in members and kinds.get(s) in NON_EQ_SERIES}
            rejected = sorted(wanted - accepted.keys())
            diagnostics.append({'source_url':url,'status':'observed','withheld_symbols':rejected})
            if len(accepted) > len(best[0]):
                best = (accepted, {s:kinds[s] for s in accepted}, sha256(raw).hexdigest(), url)
            if len(accepted) == len(wanted):
                break
        except Exception as exc:
            diagnostics.append({'source_url':url,'status':'source_unavailable','error_type':type(exc).__name__})
    return (*best, diagnostics)

def current_non_eq_sample(*,get,parse,urls):
    """Freeze one complete current roster; never silently drop a non-EQ member."""
    for url in urls:
        try:
            raw=get(url,2_000_000)
            members,kinds,_=parse(raw)
            selected=tuple(sorted(s for s in members if kinds.get(s) in NON_EQ_SERIES))
            if not 1<=len(selected)<=10:
                continue
            return selected,url,raw
        except Exception:
            continue
    raise ValueError("current bounded non-EQ roster unavailable")
