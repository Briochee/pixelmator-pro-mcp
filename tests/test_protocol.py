from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters


ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def test_stdio_tool_discovery_calls_errors_images_and_ui_release():
    async def scenario() -> None:
        environment = os.environ.copy()
        source_path = str(ROOT / "src")
        existing = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = source_path if not existing else source_path + os.pathsep + existing
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "tests.protocol_server"],
            env=environment,
            cwd=ROOT,
        )
        async with asyncio.timeout(20):
            async with Client(params, mode="legacy", read_timeout_seconds=10) as client:
                await exercise(client)

    async def exercise(client: Client) -> None:
            tool_result = await client.list_tools()
            names = {tool.name for tool in tool_result.tools}
            assert names == {
                "app_status",
                "document_info",
                "process_image",
                "preview",
                "workflow_list",
                "workflow_validate",
                "workflow_run",
                "run_status",
                "run_cancel",
                "ui_observe",
                "ui_act",
                "ui_release",
            }
            process_schema = next(tool.input_schema for tool in tool_result.tools if tool.name == "process_image")
            assert {"input_path", "edits", "output_path"} <= set(process_schema["properties"])

            status = await client.call_tool("app_status", {})
            assert status.structured_content["target"]["bundle_id"] == "com.pixelmatorteam.pixelmator.x"

            info = await client.call_tool("document_info", {"path": "C:/fixtures/sample.pxd"})
            assert info.structured_content["document"]["canvas"] == {"width": 1600, "height": 900}

            failure = await client.call_tool("document_info", {"path": "error"})
            assert failure.is_error is True
            assert failure.structured_content["error"]["code"] == "wrong_edition"
            assert failure.structured_content["error"]["details"]["path"] == "error"

            image_failure = await client.call_tool("document_info", {"path": "image-error"})
            assert image_failure.is_error is True
            assert any(item.type == "image" for item in image_failure.content)
            assert "png_base64" not in str(image_failure.structured_content)
            assert all("iVBOR" not in item.text for item in image_failure.content if item.type == "text")

            edited = await client.call_tool(
                "process_image",
                {
                    "input_path": "C:/fixtures/sample.pxd",
                    "edits": [
                        {"op": "replace_text", "layer_path": ["Card", "Headline"], "text": "Hello \"world\""},
                        {"op": "resize", "width": 1200, "preserve_aspect": True},
                    ],
                    "output_path": "C:/fixtures/output.png",
                },
            )
            assert edited.structured_content["output"]["width"] == 1200
            assert edited.structured_content["output"]["height"] == 675

            preview = await client.call_tool("preview", {"path": "C:/fixtures/sample.pxd"})
            assert any(item.type == "image" and item.mime_type == "image/png" for item in preview.content)
            assert "image" not in preview.structured_content

            observed = await client.call_tool("ui_observe", {"capture": True})
            assert observed.structured_content["observation_id"] == "observation-fake"
            assert any(item.type == "image" for item in observed.content)
            acted = await client.call_tool(
                "ui_act",
                {"observation_id": "observation-fake", "action": "press", "element_id": "element-1"},
            )
            assert acted.structured_content["verified"] is True
            assert any(item.type == "image" for item in acted.content)
            assert "png_base64" not in str(acted.structured_content)
            released = await client.call_tool("ui_release", {})
            assert released.structured_content["released"] is True

            after_ui = await client.call_tool("document_info", {"path": "C:/fixtures/sample.pxd"})
            assert after_ui.is_error is False

    asyncio.run(scenario())
