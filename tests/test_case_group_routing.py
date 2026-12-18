import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from applications.chat.services import model_health
from applications.conversation.services import artifact_case_groups as grouping
from services import model_gateway, sandbox_agents


class CaseRoutingTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.values = {
            "CHAT_DIRECT_BASE_URL": "https://direct.test/v1", "CHAT_DIRECT_API_KEY": "test",
            "CHAT_CCR_BASE_URL": "https://ccr.test/v1", "CHAT_CCR_AUTH_MODE": "none",
            "CHAT_MODEL_REGISTRY": json.dumps([
                {"id": key, "direct_model": "local-" + key} for key in "abcd"
            ]),
        }
        self.samples = [
            dict(model=key, status=status, stale=False, latency_ms=latency)
            for latency, (key, status) in enumerate(zip("abcd", ["busy", "unavailable", "healthy", "healthy"]))
        ]
        self.calls = []
        self.results = []
        self.enterContext(patch.object(model_gateway, "_values", return_value=lambda k: self.values.get(k, "")))
        self.enterContext(patch.object(model_gateway, "_route_priority", side_effect=sandbox_agents.model_route_priority))
        self.enterContext(patch.object(model_health, "health", return_value=self.samples))
        self.load = model_health.ModelLoad(lambda: self._offline())
        self.enterContext(patch.object(model_health, "model_load", self.load))
        self.enterContext(patch.object(httpx.AsyncClient, "_transport_for_url", return_value=httpx.MockTransport(self.reply)))
        self.enterContext(patch.object(grouping.PROJECT_CONFIG, "CASE_GROUPING_MAX_TOKENS", 1234))
        self.cases = [dict(id=str(i), name="测试", preconditions="", expected="", steps=[]) for i in range(2)]

    def _offline(self):
        raise OSError("offline Redis")

    def reply(self, request):
        mode = self.values["CHAT_CCR_AUTH_MODE"] if request.url.host == "ccr.test" else "bearer"
        self.assertEqual(request.headers.get("Authorization"), "Bearer test" if mode == "bearer" else None)
        self.assertEqual(request.headers.get("x-api-key"), "test" if mode == "api_key" else None)
        body = json.loads(request.content)
        ids = [item["id"] for item in json.loads(body["messages"][-1]["content"])]
        self.calls.append((request.url.host, body["model"], len(ids)))
        self.assertEqual(body["response_format"], {"type": "json_object"})
        if grouping.PROJECT_CONFIG.CASE_GROUPING_MAX_TOKENS is None:
            self.assertNotIn("max_tokens", body)
        else:
            self.assertEqual(body["max_tokens"], 1234)
        code = self.results.pop(0) if self.results else 200
        if code == 503:
            return httpx.Response(503, json={"error": {"message": "unavailable"}})
        content = json.dumps({"groups": [{"title": "要点", "case_ids": ids if code != "bad" else ["unknown"]}]})
        return httpx.Response(200, json={"id": "1", "model": body["model"], "object": "chat.completion",
            "created": 1, "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                      "finish_reason": "length" if code == "cut" else "stop"}]})

    async def test_default_omits_limit_on_direct_and_ccr(self):
        fields = type(grouping.PROJECT_CONFIG).model_fields
        self.assertEqual(fields["CASE_GROUPING_TIMEOUT_SECONDS"].default, 1800)
        self.assertIsNone(fields["CASE_GROUPING_MAX_TOKENS"].default)
        self.results = [503, 503]
        with patch.object(grouping.PROJECT_CONFIG, "CASE_GROUPING_MAX_TOKENS", None):
            await grouping._model_groups_complete(self.cases)
        self.assertEqual(len(self.calls), 3)

    async def test_filtered_pool_direct_then_ccr(self):
        self.results = [503, 503]
        result = await grouping._model_groups_complete(self.cases)
        self.assertEqual(result[0]["case_ids"], ["0", "1"])
        self.assertEqual(self.calls, [("direct.test", "local-c", 2), ("direct.test", "local-d", 2), ("ccr.test", "c", 2)])
        self.assertFalse(self.load._local)

    async def test_ccr_first_and_load(self):
        self.values["CHAT_MODEL_ROUTE_PRIORITY"] = "ccr"
        self.results = [503]
        async with self.load.track("c", "another-task"):
            await grouping._model_groups_complete(self.cases)
        self.assertEqual(self.calls, [("ccr.test", "d", 2), ("direct.test", "local-d", 2)])

    async def test_ccr_credentials(self):
        self.values.update(CHAT_MODEL_ROUTE_PRIORITY="ccr", CHAT_CCR_API_KEY="test")
        for mode in ("api_key", "bearer"):
            self.values["CHAT_CCR_AUTH_MODE"] = mode
            await grouping._model_groups_complete(self.cases)
            self.assertEqual(self.calls[-1][0], "ccr.test")

    async def test_timeout_releases_load(self):
        async def stall(*args, **kwargs):
            await asyncio.sleep(10)
        with patch.object(grouping.PROJECT_CONFIG, "CASE_GROUPING_TIMEOUT_SECONDS", 1), \
             patch.object(sandbox_agents, "routed_completion", stall):
            with self.assertRaises(TimeoutError):
                await grouping._model_groups_complete(self.cases)
        self.assertFalse(self.load._local)

    async def test_split_truncated_and_invalid_coverage(self):
        for reason in ("cut", "bad"):
            self.results = [reason]
            result = await grouping._model_groups_complete(self.cases)
            self.assertEqual([g["case_ids"] for g in result], [["0"], ["1"]])
            self.assertEqual([n for _, _, n in self.calls[-3:]], [2, 1, 1])

    async def test_unavailable_keeps_cases(self):
        self.samples.clear()
        result = await self.derive()
        self.assertEqual(result["grouping_status"], "failed")
        self.assertEqual(result["groups"][0]["case_ids"], ["0", "1"])
        self.assertFalse(self.calls)

    async def derive(self):
        artifact = SimpleNamespace(id="123", path=Path.cwd() / "test.xlsx")
        return await grouping.derive_case_groups(artifact, {"base_hash": "abc", "cases": self.cases}, use_legacy=False)

    async def test_failed_routes_release_load(self):
        self.results = [503] * 3
        self.assertEqual((await self.derive())["grouping_status"], "failed")
        self.assertFalse(self.load._local)

    async def test_batch_boundary(self):
        self.cases = [dict(self.cases[0], id=str(i)) for i in range(81)]
        result = await self.derive()
        self.assertEqual([n for _, _, n in self.calls], [80, 1])
        self.assertEqual(len(result["groups"][0]["case_ids"]), 81)

    async def test_agent_session_keeps_non_streaming_failover(self):
        config = model_gateway.model_environment("c", direct_order=["c", "d"])
        attempts = []

        async def respond(active):
            attempts.append(active.model)
            if len(attempts) == 1:
                raise httpx.ConnectError("offline")
            return "ok"

        with patch.object(sandbox_agents.OpenAIChatCompletionsModel, "get_response", respond), \
             patch.object(sandbox_agents, "set_tracing_disabled"):
            async with sandbox_agents.model_session("c", config=config) as model:
                self.assertEqual(await model.get_response(), "ok")
        self.assertEqual(attempts, ["local-c", "local-d"])
