import asyncio
import os

import pytest

from P4PCore.common.manager.Events import Events
from P4PCore.common.util.BytesCoverter import itob
from P4PCore.core.FragmentNet import FragmentNet
from P4PCore.core.Net import Net
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.protocol.Protocol import (
    FragmentPacketElementSize,
    PacketElementSize,
    PacketFlag,
    SOCKET_BUFFER,
)


MAGIC = b"P4P6"


class RecordingNetHandler(NetHandler):
    def __init__(self):
        self.receivedData = []

    async def handle(self, data: bytes, _: tuple[str, int]) -> None:
        self.receivedData.append(data)


def makeFragment(fragmentId: bytes, index: int, total: int, data: bytes) -> bytes:
    return (
        itob(PacketFlag.FRAGMENT, PacketElementSize.PACKET_FLAG)
        + fragmentId
        + index.to_bytes(FragmentPacketElementSize.FRAGMENT_INDEX, "big")
        + total.to_bytes(FragmentPacketElementSize.FRAGMENT_TOTAL, "big")
        + data
    )


def fragmentPayloadSize() -> int:
    return SOCKET_BUFFER - len(MAGIC) - FragmentPacketElementSize.HEADER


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
        handler = RecordingNetHandler()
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

    @pytest.mark.asyncio
    async def testEmptyAndSmallPayloadCommunication(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, registry=net)
        handler = RecordingNetHandler()
        fragmentNet.registerHandler(handler)

        senderNet = Net(Events(), MAGIC)
        senderFragmentNet = FragmentNet(senderNet)
        await net.begin()
        await senderNet.begin()

        try:
            addr = (
                "127.0.0.1",
                net._protocolV4.transport.get_extra_info("sockname")[1],
            )
            assert senderFragmentNet.sendTo(b"", addr)
            assert senderFragmentNet.sendTo(b"small", addr)
            await asyncio.sleep(0.2)
            assert handler.receivedData == [b"", b"small"]
        finally:
            await senderNet.end()
            await net.end()

    def testInvalidLimitsRaiseValueError(self):
        net = Net(Events(), MAGIC)
        for kwargs in (
            {"fragmentsMaxSize": 0},
            {"fragmentsTimeoutSeconds": 0},
            {"maxFragmentsPerPayload": 0},
            {"maxPayloadSize": 0},
            {"maxPendingPerAddress": 0},
            {"maxPendingBytes": 0},
        ):
            with pytest.raises(ValueError):
                FragmentNet(net, **kwargs)

    def testOversizedPayloadIsNotSent(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, maxPayloadSize=100, maxFragmentsPerPayload=2)
        assert not fragmentNet.sendTo(os.urandom(101), ("127.0.0.1", 8080))
        assert not fragmentNet.sendTo(
            os.urandom(fragmentPayloadSize() * 2 + 1), ("127.0.0.1", 8080)
        )

    @pytest.mark.asyncio
    async def testPendingPerAddressLimit(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, maxPendingPerAddress=2)
        handler = RecordingNetHandler()
        fragmentNet.registerHandler(handler)
        addr = ("203.0.113.1", 40000)
        junk = b"x" * fragmentPayloadSize()

        for fragmentId in (b"a", b"b", b"c"):
            await fragmentNet.handle(
                makeFragment(
                    fragmentId * FragmentPacketElementSize.FRAGMENT_ID, 0, 4, junk
                ),
                addr,
            )
        assert len(fragmentNet._pendingFragments) == 2
        assert handler.receivedData == []

    @pytest.mark.asyncio
    async def testOversizedTotalAndShortFragmentAreDropped(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, maxFragmentsPerPayload=4)
        addr = ("203.0.113.1", 40000)
        fragmentId = b"a" * FragmentPacketElementSize.FRAGMENT_ID

        await fragmentNet.handle(
            makeFragment(fragmentId, 0, 5, b"x" * fragmentPayloadSize()), addr
        )
        await fragmentNet.handle(makeFragment(fragmentId, 0, 4, b"short"), addr)
        assert len(fragmentNet._pendingFragments) == 0

    @pytest.mark.asyncio
    async def testGlobalLimitDoesNotEvictPending(self):
        net = Net(Events(), MAGIC)
        fragmentNet = FragmentNet(net, fragmentsMaxSize=1, maxPendingPerAddress=100)
        junk = b"x" * fragmentPayloadSize()
        firstId = b"a" * FragmentPacketElementSize.FRAGMENT_ID
        secondId = b"b" * FragmentPacketElementSize.FRAGMENT_ID

        await fragmentNet.handle(
            makeFragment(firstId, 0, 4, junk), ("203.0.113.1", 40000)
        )
        await fragmentNet.handle(
            makeFragment(secondId, 0, 4, junk), ("203.0.113.2", 40000)
        )
        assert list(fragmentNet._pendingFragments)[0][1] == firstId
