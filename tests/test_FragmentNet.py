import asyncio
import os

import pytest

from P4PCore.common.manager.Events import Events
from P4PCore.core.FragmentNet import FragmentNet
from P4PCore.core.Net import Net
from P4PCore.core.abstract.NetHandler import NetHandler


MAGIC = b"P4P5"


class TestFragmentNet:
    @pytest.mark.asyncio
    async def testSmallPayloadIsSentAsFragmentsOnly(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net)

        await net.begin()
        try:
            assert fragmentNet.sendTo(b"small", ("127.0.0.1", 8080))
        finally:
            await net.end()

    @pytest.mark.asyncio
    async def testFragmentedCommunication(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, registry=net)

        class TestNetHandler(NetHandler):
            def __init__(self):
                self.receivedData = []

            async def handle(self, data: bytes, _: tuple[str, int]) -> None:
                self.receivedData.append(data)

        handler = TestNetHandler()
        fragmentNet.registerHandler(handler)

        senderNet = Net(Events(), MAGIC)
        senderFragmentNet = FragmentNet(senderNet)
        await net.begin()
        await senderNet.begin()

        try:
            testData = os.urandom(5000)
            addr = (
                "127.0.0.1",
                net._protocolV4.transport.get_extra_info("sockname")[1],
            )
            assert senderFragmentNet.sendTo(testData, addr)
            await asyncio.sleep(0.2)
            assert handler.receivedData == [testData]
        finally:
            await senderNet.end()
            await net.end()

