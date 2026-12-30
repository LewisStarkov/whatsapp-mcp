import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import accounts
import main


class AccountTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(accounts, "ROOT", self.root))
        self.enterContext(patch.dict(accounts.bridges, clear=True))
        self.bridge = self.enterContext(patch.object(accounts, "Bridge"))
        self.bridge.return_value.process.poll.return_value = None
        self.bridge.return_value.status.return_value = {"status": "scan_qr", "qr": "test-only"}

    async def test_login(self):
        result = await main.mcp.call_tool("whatsapp_login", {"account": "home"})
        self.assertEqual(result[0].mimeType, "image/png")
        self.assertTrue(base64.b64decode(result[0].data).startswith(b"\x89PNG"))
        self.assertEqual(main.list_accounts(), [{"account": "home", "status": "scan_qr"}])
        self.bridge.return_value.status.return_value = {"status": "connected"}
        self.assertEqual(main.whatsapp_login("home")["status"], "connected")
        self.bridge.assert_called_once_with("home")

    async def test_routing(self):
        self.bridge.return_value.status.return_value = {"status": "connected"}
        main.whatsapp_login("work")
        with patch.object(main, "whatsapp_list_chats", return_value=[]) as query:
            query.side_effect = lambda **kwargs: [{"correct": accounts.active.get() is self.bridge.return_value}]
            result = await main.mcp.call_tool("list_chats", {"account": "work"})
            self.assertIn('"correct": true', result[0].text)
        self.assertIsNone(accounts.active.get(None))
        self.assertEqual(accounts.directory("default"), self.root)
        with self.assertRaises(ValueError):
            main.send_message(recipient="1", message="test", account="unknown")
        for alias in ("../work", "/tmp", "Work", ""):
            with self.assertRaises(ValueError):
                main.whatsapp_login(alias)
