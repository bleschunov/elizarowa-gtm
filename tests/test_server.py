import asyncio
import tempfile
import unittest
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from gtm.launch import codex_args
from gtm.server import NAMES
import sys


class TestServer(unittest.TestCase):
    def test_scoped_config(self):
        args=codex_args('test@gmail.com', Path('/tmp/a folder/клиент'))
        self.assertNotIn('--yolo',args)
        self.assertIn('workspace-write',args)
        self.assertEqual(sum('approval_mode' in a for a in args),len(NAMES))
        self.assertTrue(all('kate_mail.tools.' in a for a in args if 'approval_mode' in a))

    def test_mcp_transport(self):
        async def run(path):
            # No real email client or credentials involved. Same process protocol as live.
            code = """
from gtm.campaign import Campaign
from gtm.server import create_server
from pathlib import Path
from types import SimpleNamespace
import sys
mail=SimpleNamespace(sender='demo@gmail.com',search=lambda *a:[])
c=Campaign(Path(sys.argv[1]),mail)
c.import_prior()
create_server(c).run(transport='stdio')
"""
            params=StdioServerParameters(command=sys.executable,args=['-c',code,path])
            async with stdio_client(params) as (reader,writer):
                async with ClientSession(reader,writer) as s:
                    await s.initialize()
                    tools=(await s.list_tools()).tools
                    self.assertEqual(set(t.name for t in tools),set(NAMES))
                    for name in ('begin','status','poll'):
                        r=await s.call_tool(name,{})
                        self.assertFalse(r.isError)
                        self.assertIn('sent_first',r.content[0].text)
                    r=await s.call_tool('respond',{'message_id':'not_known','action':'answer','text':'Hello'})
                    self.assertIn('error',r.content[0].text)
        with tempfile.TemporaryDirectory() as path:
            asyncio.run(run(path))


if __name__=='__main__':
    unittest.main()
