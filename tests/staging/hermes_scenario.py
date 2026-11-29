import hashlib
import json
import os
import secrets
from types import SimpleNamespace
from unittest.mock import patch

from gateway.belocito import respond
from gateway.belocito_memory import FinancialMemory
from gateway import analytics


def event(content, finish=None, tool=None):
    delta = SimpleNamespace(content=content, refusal=None, tool_calls=tool, function_call=None)
    return SimpleNamespace(choices=[SimpleNamespace(index=0, delta=delta, finish_reason=finish)])


def stream(*events):
    yield from events


def tool_model(name, args):
    def reply(**request):
        messages = request["messages"]
        if messages[-1]["role"] == "tool":
            evidence = json.loads(messages[-1]["content"])
            if "error" in evidence:
                raise AssertionError(evidence["error"])
            if name in ("monthly_spending", "spending_anomalies"):
                assert set(evidence) == {"display", "status"} and evidence["display"].startswith("[[belo_")
                assert evidence["status"] == "available"
            return stream(event(evidence.get("display", "Listo.")), event("", "stop"))
        assert "Account environment: staging" in messages[0]["content"]
        assert "Keep environment labels out of ordinary chat replies" in messages[0]["content"]
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert name in names, name
        assert "belo_confirm_transfer" not in names
        fn = SimpleNamespace(name=name, arguments=json.dumps(args))
        part = SimpleNamespace(index=0, id="synthetic_tool", type="function", function=fn)
        return stream(event(None, tool=[part]), event("", "tool_calls"))
    return reply


def main():
    if os.environ.get("BANK_ENVIRONMENT") != "staging" or os.environ.get("STAGING_TEST_RUN") != "1":
        raise SystemExit("This scenario requires isolated staging.")
    profile, session = secrets.token_hex(32), secrets.token_hex(32)
    binding = hashlib.sha256(b"30x-staging:luna").hexdigest()

    def ask(text, name, args):
        return respond(text, binding, profile, secrets.token_hex(32), session=session,
                       channel="telegram", call=tool_model(name, args))

    with patch.dict(os.environ, {"OPENAI_API_KEY": "offline-model-transport"}):
        balance = ask("¿Tengo saldo en XAF?", "belo_get_balances", {"scope": "assets", "assets": ["XAF"]})
        assert "XAF 0" in balance, balance
        proposal = ask("Aparta 1 USDT para mi viaje", "belo_preview_fund_vault", {"vaultId": "1", "amount": "1"})
        assert "http://127.0.0.1:18080/belo/approve/" in proposal, proposal
        request = "Ana de Belo quiero que desde ahora me avises si estoy usando 15% más dinero en comparación al mes anterior"
        memory = FinancialMemory(profile, secrets.token_hex(32))
        memory.bind_analytics(binding, session)
        review = ask(request, "prepare_personal_alert", {"kind": "monthly_spending_increase", "percent": 15, "language": "es"})
        assert "15" in review and not memory.call("list_spending_alerts", {})["skills"]
        ask("sí", "list_spending_alerts", {})
        skills = memory.call("list_spending_alerts", {})
        assert "15" in json.dumps(skills), skills
        assert analytics.sync_history(analytics.database_path(), profile, binding, page_budget=40)
        report = ask("¿Cuánto gasté en USDT este mes?", "monthly_spending", {"language": "es", "currency": "USDT"})
        assert "USDT" in report and "¿Quieres el desglose?" in report
        anomalies = ask("Anything unusual this month?", "spending_anomalies", {"language": "en"})
        assert " · Shopping · " in anomalies and "Unusual spending" in anomalies
        draft = ask("Guarda mi factura mensual de energía por 70 COP", "prepare_obligation",
                    {"label": "energía", "amount": "70", "currency": "COP", "recurrence": "monthly", "due_date": None, "language": "es"})
        assert "70" in draft, draft
        confirmed = ask("sí", "list_obligations", {})
        assert "Guardé" in confirmed, confirmed
        assert any(row["label"] == "energía" for row in memory.call("list_obligations", {})["obligations"])
    print("Staging Hermes verified balance, vault approval, persistent user skill and obligation confirmation.")


if __name__ == "__main__":
    main()
