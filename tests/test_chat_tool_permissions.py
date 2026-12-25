import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agents.tool_context import ToolContext

from applications.chat.sandbox.document_tools import chat_workspace_tools
from services import sandbox_agents


class ChatToolPermissions(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(tmp).resolve()
        self.work = self.root / "work"
        self.output = self.root / "output"
        self.input = self.root / "input"
        for directory in (self.work / "tmp", self.output, self.input / "attachments",
                          self.input / "skills/1", self.input / "skills/2"):
            directory.mkdir(parents=True)
        self.enterContext(patch.dict(sys.modules, {"keenrobot_sandbox_agents": sandbox_agents}))
        self.tools, self.grant = self.make_tools()

    def make_tools(self, creator=False):
        tools, grant = chat_workspace_tools(self.work, input_dir=self.input, output_dir=self.output, creator=creator)
        return {tool.name: tool for tool in tools}, grant

    async def invoke(self, name, **args):
        data = json.dumps(args)
        ctx = ToolContext(context=None, tool_name=name, tool_call_id="test", tool_arguments=data)
        return await self.tools[name].on_invoke_tool(ctx, data)

    async def test_tools_are_explicit(self):
        self.assertEqual(set(self.tools), {"Read", "Glob", "Grep", "Write", "Edit", "ReadDocument",
                                          "WriteSpreadsheet", "WriteDocument"})
        self.assertEqual(set(self.make_tools(True)[0]), set(self.tools) | {"PackSkill"})
        self.assertNotIn("Bash", [t.name for t in sandbox_agents.workspace_tools(self.work)])
        self.assertIn("Bash", [t.name for t in sandbox_agents.workspace_tools(self.work, allow_shell=True)])

    async def test_private_paths(self):
        for path in (self.work / "tmp/private.txt", self.work / "internal.py", self.input / "request.json",
                     self.input / "attachments/.env", self.output / "private.key",
                     self.output / "keenrobot_sandbox_agents.py"):
            path.write_text("private-marker")
            result = await self.invoke("Read", path=str(path))
            self.assertNotIn("private-marker", result)
            await self.invoke("Write", path=str(path), content="changed")
            await self.invoke("Edit", path=str(path), old_text="private-marker", new_text="changed")
            self.assertEqual(path.read_text(), "private-marker")
        self.assertNotIn(".env", await self.invoke("Glob", directory=str(self.input / "attachments"), pattern="*"))
        self.assertNotIn("private-marker", await self.invoke("Grep", directory=str(self.output), text="private"))
        self.assertNotIn("private-marker", await self.invoke("Read", path="../tmp/private.txt"))

    async def test_skill_grant_is_local_and_read_only(self):
        first = self.input / "skills/1/a.txt"
        second = self.input / "skills/2/a.txt"
        for path in (first, second):
            path.write_text("skill-marker")
        self.assertNotIn("skill-marker", await self.invoke("Read", path=str(first)))
        self.grant(1)
        self.assertEqual(await self.invoke("Read", path=str(first)), "skill-marker")
        self.assertNotIn("skill-marker", await self.invoke("Read", path=str(second)))
        await self.invoke("Write", path=str(first), content="changed")
        self.assertEqual(first.read_text(), "skill-marker")
        self.tools, _ = self.make_tools()
        self.assertNotIn("skill-marker", await self.invoke("Read", path=str(first)))

    async def test_task_documents(self):
        source = self.input / "attachments/spec.txt"
        source.write_text("example")
        self.assertEqual(await self.invoke("Read", path=str(source)), "example")
        await self.invoke("Write", path="notes.txt", content="notes")
        self.assertEqual(await self.invoke("Read", path="notes.txt"), "notes")
        dest = str(self.output / "report.xlsx")
        await self.invoke("WriteSpreadsheet", path=dest, sheet="Cases", rows=[["example"]])
        self.assertEqual(await self.invoke("ReadDocument", path=dest, section="Cases"), "example")
        denied = self.work / "tmp/report.xlsx"
        await self.invoke("WriteSpreadsheet", path=str(denied), sheet="Cases", rows=[["example"]])
        self.assertFalse(denied.exists())
