"""MSK-only event vocabulary, separate from channel project source."""
from incident_adapter import prepare

ALIASES = {
    ("portfolio_doctor", "STALE_PRICES"): ("DATA_MISSING", "INVESTIGATE"),
    ("portfolio_doctor", "NO_PRICES"): ("DATA_MISSING", "INVESTIGATE"),
    ("smart_chart", "previous_close_continuity"): ("DATA_MISSING", "INVESTIGATE"),
    ("ai_connector", "AI_ALL_PROVIDERS_UNAVAILABLE"): ("PROVIDER_UNAVAILABLE", "BLOCKED"),
    ("daily_screen", "SCREENING COMPLETE — NO QUALIFYING SETUP TODAY"): ("NO_ACTION", "NO_ACTION"),
    ("daily_screen", "SCREENING INCOMPLETE — VERIFIED DATA PENDING"): ("DATA_MISSING", "INVESTIGATE"),
}


def prepare_event(event, *, ledger=None):
    return prepare(event, project="msk", aliases=ALIASES, ledger=ledger)
