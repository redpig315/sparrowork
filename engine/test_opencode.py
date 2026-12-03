"""OpenCode Zen 匿名免费目录、激活与模型适配回归测试。

运行：python -m unittest engine.test_opencode -v
"""
from __future__ import annotations

import importlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from . import config
from .context.manager import ContextMode, ModelProfile
from .models import opencode
from .models import adapter as adapter_mod


def catalog_model(model_id: str = "big-pickle", **overrides) -> dict:
    model = {
        "id": model_id,
        "name": "Big Pickle",
        "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
        "limit": {"context": 200000},
        "modalities": {"input": ["text"], "output": ["text"]},
        "tool_call": True,
    }
    model.update(overrides)
    return model


class OpenCodeCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_parse_nested_and_legacy_zero_prices(self) -> None:
        legacy = catalog_model("legacy-free", cost={"input": 0, "output": 0})
        image = catalog_model(
            "vision-free",
            modalities={"input": ["text", "image/png"], "output": ["text"]},
        )
        models = opencode.parse_free_models({"data": [catalog_model(), legacy, image]})
        self.assertEqual([item["id"] for item in models], ["big-pickle", "legacy-free", "vision-free"])
        self.assertEqual(models[0]["context_window"], 200000)
        self.assertTrue(models[0]["tool_call_support"])
        self.assertTrue(models[2]["is_multimodal"])

    async def test_parse_excludes_paid_unknown_and_unusable_models(self) -> None:
        excluded = [
            catalog_model("input-paid", cost={"input": 0.1, "output": 0}),
            catalog_model("output-paid", cost={"input": 0, "output": 0.1}),
            catalog_model("unknown-price", cost={"input": None, "output": 0}),
            catalog_model("boolean-price", cost={"input": False, "output": 0}),
            catalog_model("missing-cost", cost=None),
            catalog_model("image-only", modalities={"input": ["text"], "output": ["image"]}),
            catalog_model("deprecated", status="deprecated"),
            catalog_model(""),
        ]
        self.assertEqual(opencode.parse_free_models({"data": excluded}), [])

    async def test_parse_rejects_malformed_catalog(self) -> None:
        with self.assertRaisesRegex(opencode.OpenCodeCatalogError, "缺少 data"):
            opencode.parse_free_models({"models": []})

    async def test_fetch_uses_anonymous_headers_and_timeout(self) -> None:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["headers"] = request.headers
            return httpx.Response(200, json={"data": [catalog_model()]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(opencode.httpx, "AsyncClient", return_value=client) as factory:
            models = await opencode.fetch_free_models()
        self.assertEqual(models[0]["id"], "big-pickle")
        self.assertEqual(seen["url"], f"{opencode.BASE_URL}/models")
        self.assertEqual(seen["headers"]["authorization"], "Bearer public")
        self.assertEqual(seen["headers"]["x-opencode-client"], opencode.CLIENT_NAME)
        self.assertEqual(factory.call_args.kwargs["timeout"], 10)

    async def test_fetch_maps_timeout_http_and_json_errors(self) -> None:
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        cases = [
            (timeout_handler, "超时"),
            (lambda request: httpx.Response(503, text="unavailable"), "HTTP 503"),
            (lambda request: httpx.Response(200, text="not-json"), "格式异常"),
        ]
        for handler, expected in cases:
            with self.subTest(expected=expected):
                client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                with patch.object(opencode.httpx, "AsyncClient", return_value=client):
                    with self.assertRaisesRegex(opencode.OpenCodeCatalogError, expected):
                        await opencode.fetch_free_models()


class OpenCodeAdapterTests(unittest.IsolatedAsyncioTestCase):
    def adapter(self) -> adapter_mod.ModelAdapter:
        return adapter_mod.ModelAdapter({
            "base_url": opencode.BASE_URL,
            "api_key": "must-not-be-used",
            "model_id": "big-pickle",
            "provider": "opencode",
            "context_window": 200000,
            "request_timeout": 10,
            "reasoning": "off",
            "context_mode": "small",
        })

    async def test_probe_only_reads_catalog_without_spending_chat_quota(self) -> None:
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"data": [catalog_model()]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        target = self.adapter()
        profile = await target.probe(client)
        self.assertTrue(target.connected)
        self.assertEqual(profile.tool_call_support, "native")
        self.assertEqual(profile.context_window, 200000)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].url.path, "/zen/v1/models")
        self.assertEqual(seen[0].headers["authorization"], "Bearer public")

    async def test_chat_uses_public_identity_and_no_llamacpp_reasoning_fields(self) -> None:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["headers"] = request.headers
            seen["payload"] = json.loads(request.content)
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                "usage": {"total_tokens": 3},
            })

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(adapter_mod.httpx, "AsyncClient", return_value=client):
            result = await self.adapter().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "OK")
        self.assertEqual(seen["headers"]["authorization"], "Bearer public")
        self.assertEqual(seen["headers"]["x-opencode-client"], opencode.CLIENT_NAME)
        self.assertNotIn("chat_template_kwargs", seen["payload"])
        self.assertNotIn("reasoning_effort", seen["payload"])
        self.assertTrue(seen["payload"]["stream"] is False)

    async def test_stream_uses_anonymous_headers_and_parses_sse(self) -> None:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["headers"] = request.headers
            seen["payload"] = json.loads(request.content)
            body = (
                'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
                'data: [DONE]\n\n'
            )
            return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(adapter_mod.httpx, "AsyncClient", return_value=client):
            chunks = [chunk async for chunk in self.adapter().chat_stream(
                [{"role": "user", "content": "hi"}],
            )]
        self.assertEqual(chunks, [{"reasoning": "think"}, {"content": "OK"}])
        self.assertEqual(seen["headers"]["authorization"], "Bearer public")
        self.assertTrue(seen["payload"]["stream"])

    async def test_free_limit_and_region_errors_are_explained_in_chinese(self) -> None:
        cases = [
            ({"error": {"type": "FreeUsageLimitError", "message": "limit"}}, "免费档"),
            ({"error": {"type": "RegionError", "message": "blocked"}}, "地区"),
            ({"error": {"type": "FreeTierError", "message": "official only"}}, "官方客户端"),
        ]
        for payload, expected in cases:
            with self.subTest(expected=expected):
                response = httpx.Response(429, json=payload)
                self.assertIn(expected, adapter_mod.ModelAdapter._describe_api_error(response))
                with self.assertRaisesRegex(RuntimeError, expected):
                    adapter_mod.ModelAdapter._raise_with_detail(response)


class OpenCodeActivationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        paths = {
            "DATA_DIR": self.root,
            "CONFIG_PATH": self.root / "config.json",
            "DB_PATH": self.root / "agent.db",
            "DOCS_DIR": self.root / "docs",
            "WORKSPACE_DIR": self.root / "workspace",
            "SESSIONS_DIR": self.root / "sessions",
            "SPILLS_DIR": self.root / "spills",
            "CALIBRATION_PATH": self.root / "calibration.json",
            "API_TOKEN_PATH": self.root / "engine_token",
        }
        patcher = patch.multiple(config, **paths)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.main = importlib.import_module("engine.main")

    async def test_catalog_endpoint_returns_reachable_error_instead_of_raising(self) -> None:
        with patch.object(opencode, "fetch_free_models", AsyncMock(return_value=[catalog_model()])):
            result = await self.main.api_opencode_free_models()
        self.assertTrue(result["reachable"])
        self.assertEqual(result["models"][0]["id"], "big-pickle")
        with patch.object(opencode, "fetch_free_models", AsyncMock(
            side_effect=opencode.OpenCodeCatalogError("网络不可达"),
        )):
            result = await self.main.api_opencode_free_models()
        self.assertFalse(result["reachable"])
        self.assertEqual(result["error"], "网络不可达")

    async def test_activation_rejects_model_outside_live_free_catalog(self) -> None:
        with patch.object(opencode, "fetch_free_models", AsyncMock(return_value=[catalog_model()])), \
                patch.object(config, "save_config") as save:
            with self.assertRaises(HTTPException) as raised:
                await self.main.api_activate_opencode_free_model("paid-model")
        self.assertEqual(raised.exception.status_code, 404)
        save.assert_not_called()

    async def test_activation_saves_public_profile_and_reconnects(self) -> None:
        selected = opencode.normalize_free_model(catalog_model())
        profile = ModelProfile("big-pickle", context_window=200000, provider="opencode")
        connection = {
            "ok": True, "error": None, "base_url": opencode.BASE_URL, "model_id": "big-pickle",
        }
        with patch.object(opencode, "fetch_free_models", AsyncMock(return_value=[selected])), \
                patch.object(self.main, "_reconnect", AsyncMock(return_value=connection)) as reconnect, \
                patch.object(self.main, "_connection_view", return_value=connection), \
                patch.object(self.main, "_adapter", SimpleNamespace(mode=ContextMode.LARGE)), \
                patch.object(self.main, "_profile", profile):
            result = await self.main.api_activate_opencode_free_model("big-pickle")

        saved = config.load_config()
        self.assertEqual(saved["active_profile"], "opencode_big-pickle")
        self.assertEqual(saved["model"]["provider"], "opencode")
        self.assertEqual(saved["model"]["api_key"], "public")
        self.assertEqual(saved["model"]["base_url"], opencode.BASE_URL)
        self.assertEqual(saved["model_profiles"]["opencode_big-pickle"]["model"]["model_id"], "big-pickle")
        self.assertEqual(result["active"], "opencode_big-pickle")
        self.assertEqual(result["config"]["model"]["api_key"], "***")
        reconnect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
