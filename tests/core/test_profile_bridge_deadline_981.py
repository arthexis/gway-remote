"""Profile-specific absolute bridge deadline, independent of job duration."""
import json
import unittest
from unittest.mock import Mock, patch

from gway_remote import mcp_bridge_transport as transport
from gway_remote import mcp_bridge_gateway_dispatch as gateway


class ProfileBridgeDeadline981(unittest.TestCase):
    def test_trickled_reply_cannot_reset_total_deadline(self):
        clock=[0.0]
        sock=Mock()
        sock.__enter__=Mock(return_value=sock)
        sock.__exit__=Mock(return_value=False)
        def recv(n):
            clock[0]+=0.4
            return b"x"
        sock.recv.side_effect=recv
        with patch.object(transport.socket,"socket",return_value=sock), \
             patch.object(transport.time,"monotonic",side_effect=lambda:clock[0]):
            with self.assertRaises(TimeoutError):
                transport.call_unix("/synthetic/socket",b"x"*32,{"synthetic":True},
                                    timeout=5,total_timeout=1)
        self.assertEqual(sock.recv.call_count,3)
        budgets=[c.args[0] for c in sock.settimeout.call_args_list]
        self.assertTrue(all(0<x<=1 for x in budgets))
        self.assertLess(budgets[-1],budgets[0])

    def test_profile_bridge_budget_is_below_proxy_and_legacy_unchanged(self):
        args={"node":"gway-001","command":"true","request_id":"a"*32}
        def start(arguments):
            return gateway.dispatch_node_tool(socket_path="/synthetic/socket",key=b"x"*32,
                    session_id="synthetic",audience="gway-001",principal="b"*24,
                    name="node_exec",arguments=arguments)
        with patch.object(gateway,"call_unix",return_value={"node":"gway-001","request_id":"a"*32}) as rpc:
            start(args)
            self.assertEqual(rpc.call_args.kwargs["timeout"],45)
            self.assertNotIn("total_timeout",rpc.call_args.kwargs)
            for profile in ("standard","extended"):
                start({**args,"profile":profile})
                self.assertEqual(rpc.call_args.kwargs["timeout"],32)
                self.assertEqual(rpc.call_args.kwargs["total_timeout"],32)
                self.assertTrue(rpc.call_args.kwargs["require_signed_reply"])
            with self.assertRaises(ValueError):
                start({**args,"profile":None})
            self.assertEqual(rpc.call_count,3)


if __name__=="__main__":
    unittest.main()
