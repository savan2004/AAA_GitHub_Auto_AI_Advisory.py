"""Bounded public source-discovery adapter, separate from daily price recovery."""
from recovery_queue_v4 import recover_one

DISCOVERY_DATASETS=frozenset(("historical_ohlcv","technical_inputs","fundamental_evidence","corporate_action"))

def recover_public_source(queue, session, dataset, *, retrieve, verify, discover=None, free_confirmed=False):
    if queue.project!="MSK" or dataset not in DISCOVERY_DATASETS:
        raise ValueError("MSK non-daily public evidence only")
    return recover_one(queue,session,dataset=dataset,retrieve=retrieve,verify=verify,
          discover=discover,free_confirmed=free_confirmed,
          reserve_ai=lambda:queue.reserve_ai(session))
