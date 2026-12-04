"""Shared console must launch Vite when producer readiness passes."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts import vehicle_console_launcher as launcher


class SharedConsoleStartupTests(unittest.TestCase):
    def test_shared_producer_gate_keeps_delivery_readiness_separate(self):
        state=dict(mode='shared',producer_enabled=True,full_stack_ready=False,error=None)
        self.assertTrue(launcher.console_ready(state))
        self.assertFalse(launcher.console_ready(dict(state,producer_enabled=False)))
        self.assertFalse(launcher.console_ready(dict(state,error='unavailable')))
        self.assertFalse(launcher.console_ready(dict(mode='fixture',full_stack_ready=False)))

    def test_healthy_shared_backend_reaches_frontend_start_before_timeout(self):
        with tempfile.TemporaryDirectory() as folder,ExitStack() as stack:
            directory=Path(folder)
            (directory/'preflight.json').write_text(json.dumps(dict(manufacturer=dict(available=True))))
            state=dict(stack_id='test-stack',mode='shared',producer_enabled=True,full_stack_ready=False,error=None)
            def get(url,**kwargs):
                if url.endswith('api/t1/stack/'):return state
                if 'api/t1/runs/' in url:return dict(runs=[])
                raise AssertionError('unexpected route: '+url)
            checks=[]
            def wait(check,children):
                self.assertTrue(check(),'Healthy shared backend was blocked by fixture readiness')
                checks.append(True)
                if len(checks)==2:(directory/'stop-request').touch()
            stack.enter_context(patch.dict(os.environ,dict(T1_CONSOLE_DB1='shared',WAYCON_NODE='/unused/node')))
            stack.enter_context(patch.object(launcher,'API','http://127.0.0.1:8002/'))
            stack.enter_context(patch.object(launcher,'URL','http://127.0.0.1:5173/'))
            stack.enter_context(patch.object(launcher,'get',side_effect=get))
            stack.enter_context(patch.object(launcher,'wait_ready',side_effect=wait))
            stack.enter_context(patch.object(launcher,'listening',return_value=False))
            stack.enter_context(patch('vehicle.common.console_stack.identity',return_value='test-stack'))
            stack.enter_context(patch.object(launcher.subprocess,'run',return_value=SimpleNamespace(returncode=0)))
            child=MagicMock();child.poll.return_value=None
            spawn=stack.enter_context(patch.object(launcher.subprocess,'Popen',return_value=child))
            stack.enter_context(patch.object(launcher.threading,'Thread'))
            stack.enter_context(patch.object(launcher.signal,'signal'))
            stack.enter_context(patch.object(launcher,'tell'))
            stack.enter_context(redirect_stdout(StringIO()))
            self.assertEqual(launcher.start_services(directory,SimpleNamespace(check=False,console_only=True)),0)
            self.assertEqual(len(checks),2)
            self.assertEqual(spawn.call_count,2)
            self.assertTrue(any('vite.js' in part for part in spawn.call_args_list[1].args[0]))


if __name__=='__main__':unittest.main()
