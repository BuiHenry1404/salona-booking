from app.agents.checkpoint import make_serde
from app.agents.salon.orchestrator.state import SalonState
from app.agents.salon.shared.schemas import Moment, PendingOutcome


def test_historical_channels_are_ignored_and_decision_roundtrips():
    obsolete = {"turn_facts", "booking_folded", "cursor", "announced_turn_ids", "sessions"}
    assert obsolete.isdisjoint(SalonState.__annotations__)
    moment = Moment(iso="2026-11-09T09:00:00+07:00", spoken="9 giờ sáng mai")
    decision = PendingOutcome(outcome="approved", proposal_id="p1", kind="book", at=moment)
    serde = make_serde()
    state = {"pending_outcome": decision.model_dump(mode="json")}
    loaded = serde.loads_typed(serde.dumps_typed(state))
    assert PendingOutcome.model_validate(loaded["pending_outcome"]) == decision
