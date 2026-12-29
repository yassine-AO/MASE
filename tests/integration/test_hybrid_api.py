from fastapi.testclient import TestClient

from backend.api.main import create_app
from tests.integration.test_task06_api import create_run, database_url, events_through_terminal, settings


def test_hybrid_choice_survives_restart(settings):
    with TestClient(create_app(settings)) as client:
        links = create_run(client, "Donne deux noms sans étude de faisabilité.")
        with client.websocket_connect(links["events_url"]) as ws:
            events = events_through_terminal(ws)
        decision = events[1]["payload"]["routing"]
        assert decision["strategy"] == "single" and decision["signal"] == "negation"
        assert decision["source"] == "llm"
        run = client.get(links["run_url"]).json()
        assert run["status"] == "completed" and run["plan_id"] == "brainstorm.direct.v1"
        assert run["execution_summary"]["llm_calls"] == 2
    with TestClient(create_app(settings)) as client:
        assert client.get(links["trace_url"]).json()["events"] == events
        replay = client.get(links["run_url"] + "/replay").json()["replay"]
        assert replay["integrity_verified"] and replay["final_result"] == run["final_result"]
